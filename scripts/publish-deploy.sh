#!/bin/sh
# Writes the Kubernetes files of one tested commit, with that commit's image tags,
# to the branch `deployed`, which Argo CD follows. Run it when both images exist:
# .github/workflows/images.yml does. One commit holds files and tags together, so the
# cluster never sees a new process before the image that contains it.
#
# A service whose image would hold the same files as the deployed one keeps its tag. A
# new tag starts a release of about seven minutes, which a change of the docs does not need.
#
#   scripts/publish-deploy.sh COMMIT
set -eu

sha=$(git rev-parse --verify "$1^{commit}")
branch=deployed
file=deploy/overlays/home/kustomization.yaml
work=$(mktemp -d)
trap 'git worktree remove --force "$work/tree" 2>/dev/null || true; rm -rf "$work"' EXIT

git fetch --quiet origin "$branch"
git worktree add --quiet --detach "$work/tree" FETCH_HEAD

# The tag of one image in a kustomization file.
tag_of() {
	sed -n -E "\|name: ghcr.io/yashedp/travelamulet-$1\$|,/newTag/ s/^ *newTag: \"([0-9a-f]{40})\"\$/\1/p" "$2"
}

# The image to run: the deployed one when nothing that goes into it has changed since.
#   choose SERVICE PATH...
choose() {
	deployed=$(tag_of "$1" "$work/tree/$file")
	shift
	if git merge-base --is-ancestor "$deployed" "$sha" 2>/dev/null &&
		git diff --quiet "$deployed" "$sha" -- "$@"; then
		echo "$deployed"
	else
		echo "$sha"
	fi
}
# What the two Dockerfiles copy. "docs" holds the API's OpenAPI files.
api=$(choose api Dockerfile .dockerignore go.mod go.sum cmd internal events content static docs/api_swagger.json docs/session_swagger.json)
ai=$(choose ai ai/Dockerfile ai/.dockerignore ai/pyproject.toml ai/uv.lock ai/README.md ai/src)

# A slower, older run must not put an older state back. Branches from before this file
# existed have the commit in both tags.
current=$(cat "$work/tree/deploy/COMMIT" 2>/dev/null || tag_of api "$work/tree/$file")
if [ "$current" != "$sha" ] && git merge-base --is-ancestor "$sha" "$current" 2>/dev/null; then
	echo "$branch already holds the newer $current."
	exit 0
fi

# Only deploy/. The workflow's token may not write workflow files, and nothing else is needed.
git -C "$work/tree" rm -r --quiet .
git archive "$sha" deploy | tar -x -C "$work/tree"
for service in api ai; do
	eval "tag=\$$service"
	sed -E "\|name: ghcr.io/yashedp/travelamulet-$service\$|,/newTag/ s/^( *newTag: ).*/\1\"$tag\"/" "$work/tree/$file" >"$work/tagged"
	cp "$work/tagged" "$work/tree/$file"
	if [ "$(tag_of "$service" "$work/tree/$file")" != "$tag" ]; then
		echo "expected an image tag of $service in $file" >&2
		exit 1
	fi
	echo "$service: $tag"
done
echo "$sha" >"$work/tree/deploy/COMMIT"

git -C "$work/tree" add --all
if git -C "$work/tree" diff --cached --quiet; then
	echo "$branch already holds $sha."
	exit 0
fi
git -C "$work/tree" commit --quiet -m "deploy: $sha"
# Refused when someone moved the branch meanwhile; the workflow then fails and can be run again.
git push --quiet origin "$(git -C "$work/tree" rev-parse HEAD):refs/heads/$branch"
echo "$branch now holds $sha."
