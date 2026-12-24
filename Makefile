GO ?= go
GO_TOOLCHAIN ?= go1.27.5
GOVULNCHECK_VERSION ?= v1.6.0
GOLANGCI_LINT_VERSION ?= v2.15.0
SWAG_VERSION ?= v2.0.0-rc6
SWAG ?= $(shell $(GO) env GOPATH)/bin/swag
GOLANGCI_LINT ?= $(shell $(GO) env GOPATH)/bin/golangci-lint
APP_BIN ?= server
DB_CLEANUP_BIN ?= dbcleanup
PIPELINE_BIN ?= pipeline
BATCH_SIZE ?= 500
MAX_BATCHES ?= 10
COMPOSE_BASE ?= docker compose -f compose.yaml
COMPOSE ?= $(COMPOSE_BASE) -f compose.development.yaml
# The cluster's platform. The images are built for it everywhere, so a missing
# amd64 wheel or package fails here and not after a merge.
IMAGE_PLATFORM ?= linux/amd64
VERIFY_IMAGE ?= travelamulet-api:verify
AI_VERIFY_IMAGE ?= travelamulet-ai:verify
UV ?= uv
POSTGRES_IMAGE ?= pgvector/pgvector:1.0.0-pg19-trixie
# An empty port lets Docker pick a free one, so checkouts do not collide.
TEST_DB_PORT ?=
KUBECTL ?= kubectl
KUBECONFORM_VERSION ?= v0.8.0
KUBERNETES_VERSION ?= 1.34.0
# Kinds that Kubernetes itself has no schema for.
CUSTOM_KINDS ?= AnalysisTemplate,Application,CustomResourceDefinition,HelmChartConfig,IngressRoute,Rollout,ScaledObject,SealedSecret,TraefikService
ACCESS_TOKEN_ALG ?= ML-DSA-44
BUF_VERSION ?= v1.76.0
BUF ?= $(GO) run github.com/bufbuild/buf/cmd/buf@$(BUF_VERSION)
# What `make events-check` compares the messages with.
EVENTS_BASE ?= origin/main

# A cache of this repository's own: verify empties it, and the default one is
# shared with every other project on the machine.
export GOLANGCI_LINT_CACHE ?= $(CURDIR)/.cache/golangci-lint

.DEFAULT_GOAL := help

.PHONY: help setup access-token-key deps tools run run-native run-ai db-cleanup test race coverage build docs govuln verify lint lint-interfaces compose-check container-build ai-sync ai-format ai-lint ai-test ai-verify evals-check evals-check-dump evals-record ai-container-build deploy-check with-test-db test-db-suites events events-check

help: ## Show available commands
	@awk 'BEGIN {FS = ":.*##"; printf "\nUsage:\n  make <target>\n\nTargets:\n"} /^[a-zA-Z0-9_-]+:.*##/ {printf "  %-18s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

setup: ## Prepare configuration, validate Compose, and build the containers
	@command -v docker >/dev/null || { echo "docker is required"; exit 1; }
	@set -eu; \
	if [ ! -f .env ]; then \
		cp .env.example .env; \
	fi; \
	read_value() { \
		awk -v key="$$1" 'index($$0, key "=") == 1 { value = substr($$0, length(key) + 2) } END { print value }' .env; \
	}; \
	set_value() { \
		key="$$1"; \
		value="$$2"; \
		tmp=$$(mktemp ".env.tmp.XXXXXX"); \
		trap 'rm -f "$$tmp"' 0 1 2 15; \
		awk -v key="$$key" -v value="$$value" ' \
			BEGIN { updated = 0 } \
			index($$0, key "=") == 1 { if (!updated) print key "=" value; updated = 1; next } \
			{ print } \
			END { if (!updated) print key "=" value } \
		' .env > "$$tmp"; \
		mv "$$tmp" .env; \
		trap - 0 1 2 15; \
	}; \
	if [ -z "$$(read_value OAUTH_STATE_ENCRYPTION_KEY)" ] || [ -z "$$(read_value API_KEY_HASH_PEPPER)" ]; then \
		command -v openssl >/dev/null 2>&1 || { echo "openssl is required to generate development secrets" >&2; exit 1; }; \
	fi; \
	if [ -z "$$(read_value OAUTH_STATE_ENCRYPTION_KEY)" ]; then \
		set_value OAUTH_STATE_ENCRYPTION_KEY "$$(openssl rand -base64 32 | tr -d '\n')"; \
	fi; \
	if [ -z "$$(read_value API_KEY_HASH_PEPPER)" ]; then \
		set_value API_KEY_HASH_PEPPER "$$(openssl rand -base64 32 | tr -d '\n')"; \
	fi
	$(COMPOSE) config --quiet
	$(COMPOSE) build

access-token-key: ## Print a single-line access-token signing key: make access-token-key [ACCESS_TOKEN_ALG=ML-DSA-44|ES256|RS256]
	@$(GO) run ./cmd/accesstokenkey -alg "$(ACCESS_TOKEN_ALG)" -single-line

deps: ## Download Go module dependencies
	$(GO) mod download

tools: ## Install local CLI tools used by Make targets
	GOTOOLCHAIN=$(GO_TOOLCHAIN) $(GO) install github.com/swaggo/swag/v2/cmd/swag@$(SWAG_VERSION)
	GOTOOLCHAIN=$(GO_TOOLCHAIN) $(GO) install github.com/golangci/golangci-lint/v2/cmd/golangci-lint@$(GOLANGCI_LINT_VERSION)

run: setup ## Run both services with Compose in the foreground
	$(COMPOSE) up --build --remove-orphans

run-native: ## Start the API server directly with Go
	$(GO) run ./cmd/server/main.go

run-ai: ai-sync ## Start the AI service directly with Python
	cd ai && $(UV) run --no-sync python -m travelamulet_ai

db-cleanup: ## Delete expired database resources in bounded batches
	$(GO) run ./cmd/dbcleanup -batch-size=$(BATCH_SIZE) -max-batches=$(MAX_BATCHES)

test: ## Run all Go tests
	$(GO) test ./...

with-test-db: ## Run a target against a temporary PostgreSQL and Kafka: make with-test-db TARGET=ai-test
	@command -v docker >/dev/null || { echo "docker is required"; exit 1; }
	@set -eu; \
	container="$$(docker run --detach --rm --tmpfs /var/lib/postgresql \
		--env POSTGRES_PASSWORD=test --publish "127.0.0.1:$(TEST_DB_PORT):5432" $(POSTGRES_IMAGE))"; \
	kafka=""; \
	trap 'docker stop --time 1 "$$container" $${kafka%% *} >/dev/null' EXIT; \
	trap 'exit 1' HUP INT TERM; \
	kafka="$$(scripts/test-kafka.sh start)"; \
	attempts=0; \
	until docker exec "$$container" pg_isready --quiet --host 127.0.0.1; do \
		attempts=$$((attempts + 1)); \
		[ "$$attempts" -lt 60 ] || { echo "PostgreSQL did not start"; exit 1; }; \
		sleep 1; \
	done; \
	port="$$(docker port "$$container" 5432/tcp | head -n 1 | sed 's/.*://')"; \
	TRAVELAMULET_POSTGRES_TEST_DSN="postgres://postgres:test@127.0.0.1:$$port/postgres?sslmode=disable" \
	TRAVELAMULET_KAFKA_TEST_BROKERS="$${kafka#* }" \
		$(MAKE) $(TARGET)

test-db-suites: ai-verify ## Run the checks of both services that use PostgreSQL and Kafka when they are there
	$(GO) test -race -covermode=atomic -coverprofile=coverage.out ./...

race: ## Run all Go tests with the race detector
	$(GO) test -race ./...

coverage: ## Generate and print Go coverage summary
	@test -f coverage.out || $(GO) test -coverprofile=coverage.out ./...
	$(GO) tool cover -func=coverage.out

build: ## Build every shipped binary
	$(GO) build -o $(APP_BIN) ./cmd/server
	$(GO) build -o $(DB_CLEANUP_BIN) ./cmd/dbcleanup
	$(GO) build -o $(PIPELINE_BIN) ./cmd/pipeline

compose-check: ## Validate the Compose configurations
	@command -v docker >/dev/null || { echo "docker is required"; exit 1; }
	$(COMPOSE_BASE) config --quiet --no-env-resolution
	$(COMPOSE) config --quiet --no-env-resolution

container-build: ## Build the API container image
	@command -v docker >/dev/null || { echo "docker is required"; exit 1; }
	docker build --platform $(IMAGE_PLATFORM) --tag $(VERIFY_IMAGE) .

ai-sync: ## Install the AI service and its tools from the lockfile
	cd ai && $(UV) sync --locked

ai-format: ai-sync ## Format the AI service and apply safe lint fixes
	cd ai && $(UV) run --no-sync ruff check --fix
	cd ai && $(UV) run --no-sync ruff format

ai-lint: ai-sync ## Check the AI service's lint and format
	cd ai && $(UV) run --no-sync ruff check
	cd ai && $(UV) run --no-sync ruff format --check

ai-test: ai-sync ## Run the AI service's tests
	cd ai && $(UV) run --no-sync pytest

ai-verify: ai-lint ai-test evals-check ## Run every AI service check except the image build

evals-check: ai-sync ## Check the evaluation questions without the Wikivoyage dump
	cd ai && $(UV) run --no-sync ruff check ../evals
	cd ai && $(UV) run --no-sync ruff format --check ../evals
	cd ai && $(UV) run --no-sync pytest -p no:cacheprovider ../evals/tests
	cd ai && $(UV) run --no-sync python -I ../evals/validate.py
	cd ai && $(UV) run --no-sync python -I ../evals/replay.py

evals-record: ai-sync ## Record CI's 30 answers: make evals-record PLACES=places.sqlite URL=http://localhost:18000
	rm -rf evals/.recording
	cd ai && $(UV) run --no-sync python -I ../evals/answers.py --url "$(URL)" --places "$(abspath $(PLACES))" \
		--out ../evals/.recording --record ../evals/.recording/rec --seconds 300 --chosen
	cd ai && $(UV) run --no-sync python -I ../evals/replay.py --pack ../evals/.recording/rec --places "$(abspath $(PLACES))"

evals-check-dump: ai-sync ## Check every quote: make evals-check-dump TITLES=titles.txt DUMP=dump.xml.bz2
	cd ai && $(UV) run --no-sync python -I ../evals/validate.py --titles "$(abspath $(TITLES))" --dump "$(abspath $(DUMP))"

ai-container-build: ## Build the AI service container image
	@command -v docker >/dev/null || { echo "docker is required"; exit 1; }
	docker build --platform $(IMAGE_PLATFORM) --tag $(AI_VERIFY_IMAGE) ai

deploy-check: ## Render the Kubernetes files and check them against the API schemas
	@if ! command -v $(KUBECTL) >/dev/null; then \
		echo "deploy-check skipped: $(KUBECTL) is not installed"; \
		exit 0; \
	fi; \
	set -e; \
	for directory in deploy/base deploy/overlays/home deploy/argocd deploy/platform/*/; do \
		echo "checking $$directory"; \
		rendered="$$($(KUBECTL) kustomize "$$directory")"; \
		printf '%s\n' "$$rendered" | $(GO) run github.com/yannh/kubeconform/cmd/kubeconform@$(KUBECONFORM_VERSION) \
			-strict -summary -kubernetes-version $(KUBERNETES_VERSION) -skip $(CUSTOM_KINDS); \
	done; \
	KUBECTL="$(KUBECTL)" scripts/check-written-answers.sh

docs: ## Regenerate OpenAPI documents
	$(SWAG) --version | grep 'v2\.'
	$(SWAG) init -v3.1 -d cmd/server,internal/handler,internal/api,internal/model -g main.go -o docs --instanceName session --outputTypes json,yaml
	$(GO) run ./cmd/openapicontract normalize docs/session_swagger.json docs/session_swagger.yaml internal/handler
	$(GO) run ./cmd/openapicontract api-docs docs/session_swagger.json docs/session_swagger.yaml docs/api_swagger.json docs/api_swagger.yaml
	$(GO) run ./cmd/openapicontract verify docs/session_swagger.json docs/session_swagger.yaml docs/api_swagger.json docs/api_swagger.yaml internal/handler internal/routes/routes.go bruno

lint: lint-interfaces ## Run linters
	$(GOLANGCI_LINT) config verify
	$(GOLANGCI_LINT) run --allow-parallel-runners ./...

lint-interfaces: ## Run consumer-owned interface analyzer
	$(GO) run ./cmd/consumeriface ./...

events: ## Generate the Go and Python code of the Kafka messages
	cd events && $(BUF) format -w && $(BUF) generate

events-check: ## Check the Kafka messages, and that messages written before can still be read
	cd events && $(BUF) format -d --exit-code && $(BUF) lint
	@if git cat-file -e "$(EVENTS_BASE):events/buf.yaml" 2>/dev/null; then \
		old="$$(mktemp -d)"; \
		trap 'rm -rf "$$old"' EXIT; \
		git archive "$(EVENTS_BASE)" events | tar -x -C "$$old"; \
		cd events && $(BUF) breaking --against "$$old/events"; \
	else \
		echo "$(EVENTS_BASE) has no messages to compare with"; \
	fi

govuln: ## Scan reachable Go code for known vulnerabilities
	GOTOOLCHAIN=$(GO_TOOLCHAIN) $(GO) run golang.org/x/vuln/cmd/govulncheck@$(GOVULNCHECK_VERSION) ./...

verify: ## Run every check for both services
	git diff --check
	$(MAKE) deploy-check
	$(MAKE) events-check
	$(MAKE) govuln
	$(MAKE) with-test-db TARGET=test-db-suites
	$(MAKE) build
	$(MAKE) docs
	@before_file="$$(mktemp)"; after_file="$$(mktemp)"; \
	shasum docs/session_swagger.json docs/session_swagger.yaml docs/api_swagger.json docs/api_swagger.yaml > "$$before_file"; \
	$(MAKE) docs; \
	shasum docs/session_swagger.json docs/session_swagger.yaml docs/api_swagger.json docs/api_swagger.yaml > "$$after_file"; \
	if ! cmp -s "$$before_file" "$$after_file"; then \
		echo "make docs is not stable"; \
		diff "$$before_file" "$$after_file" || true; \
		rm -f "$$before_file" "$$after_file"; \
		exit 1; \
	fi; \
	rm -f "$$before_file" "$$after_file"
	$(GOLANGCI_LINT) cache clean
	$(MAKE) lint
	@test -s coverage.out
	@grep -q '^mode:' coverage.out
	@grep -qv '^mode:' coverage.out
	$(MAKE) compose-check
	$(MAKE) container-build
	$(MAKE) ai-container-build
