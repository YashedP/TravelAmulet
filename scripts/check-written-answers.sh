#!/bin/sh
# Renders the cluster's files as they will be with written answers turned on, so that the
# switch does not break unnoticed while it is off. `make deploy-check` runs it.
set -eu

root=$(cd "$(dirname "$0")/.." && pwd)
copy=$(mktemp -d)
trap 'rm -rf "$copy"' EXIT

cp -R "$root/deploy" "$copy/"
home=$copy/deploy/overlays/home
grep -v '^components:' "$root/deploy/overlays/home/kustomization.yaml" >"$home/kustomization.yaml"
echo 'components: [written-answers]' >>"$home/kustomization.yaml"
"${KUBECTL:-kubectl}" kustomize "$home" >"$copy/rendered.yaml"

# Once as the settings' own name, and once in the AI service that reads them.
if [ "$(grep -c 'name: ai-model-' "$copy/rendered.yaml")" != 2 ] ||
	! grep -q 'key: OPENAI_API_KEY' "$copy/rendered.yaml"; then
	echo "with written answers on, the AI service does not read its model settings" >&2
	exit 1
fi
echo "written answers can be turned on"
