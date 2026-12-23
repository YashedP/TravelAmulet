# Build stage. It runs on the builder's own platform and cross-compiles.
FROM --platform=$BUILDPLATFORM golang:1.27.5 AS build
ARG TARGETOS TARGETARCH
WORKDIR /app

# Copy Go dependency files first so Docker can cache module downloads.
COPY go.mod go.sum ./
RUN go mod download

# Copy the rest of the project.
COPY . .

# Build static application and maintenance binaries.
RUN CGO_ENABLED=0 GOOS=$TARGETOS GOARCH=$TARGETARCH go build -trimpath -ldflags='-s -w' -o /out/ ./cmd/server ./cmd/dbcleanup ./cmd/pipeline

# Deploy stage
FROM alpine:3.25.1
WORKDIR /app

# cmd/server embeds time/tzdata for named zones; OS tzdata is unnecessary.
RUN apk add --no-cache ca-certificates && \
    adduser -D -u 10001 app

ARG VERSION=dev
ENV APP_ENV=production \
    APP_VERSION=$VERSION \
    PORT=8080

# Copy binaries and runtime assets.
COPY --from=build /out/server ./server
COPY --from=build /out/dbcleanup ./dbcleanup
COPY --from=build /out/pipeline ./pipeline
COPY --from=build /app/content ./content
COPY --from=build /app/docs/api_swagger.json /app/docs/session_swagger.json ./docs/

# SQLite, the default database outside the cluster, lives here.
RUN mkdir -p /app/data && chown -R app:app /app/data

# Numeric, so Kubernetes can check that the user is not root.
USER 10001

EXPOSE 8080

ENTRYPOINT ["./server"]
