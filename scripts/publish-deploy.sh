#!/bin/sh
# Writes the Kubernetes files of one tested commit, with that commit's image tags,
# to the branch `deployed`, which Argo CD follows. Run it when both images exist:
# .github/workflows/images.yml does. One commit holds files and tags together, so the
# cluster never sees a new process before the image that contains it.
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

# A slower, older run must not put an older state back.
current=$(sed -n -E 's/^ *newTag: "([0-9a-f]{40})"$/\1/p' "$work/tree/$file" | head -n 1)
if [ "$current" != "$sha" ] && git merge-base --is-ancestor "$sha" "$current" 2>/dev/null; then
	echo "$branch already holds the newer $current."
	exit 0
fi

# Only deploy/. The workflow's token may not write workflow files, and nothing else is needed.
git -C "$work/tree" rm -r --quiet .
git archive "$sha" deploy | tar -x -C "$work/tree"
sed -E "s/^( *newTag: ).*/\1\"$sha\"/" "$work/tree/$file" >"$work/tagged"
if [ "$(grep -c "newTag: \"$sha\"" "$work/tagged")" -ne 2 ]; then
	echo "expected two image tags in $file" >&2
	exit 1
fi
cp "$work/tagged" "$work/tree/$file"

git -C "$work/tree" add --all
if git -C "$work/tree" diff --cached --quiet; then
	echo "$branch already holds $sha."
	exit 0
fi
git -C "$work/tree" commit --quiet -m "deploy: $sha"
# Refused when someone moved the branch meanwhile; the workflow then fails and can be run again.
git push --quiet origin "$(git -C "$work/tree" rev-parse HEAD):refs/heads/$branch"
echo "$branch now holds $sha."
