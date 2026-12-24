#!/bin/sh
# Runs evals/launch.py against the services in the cluster: searches and tools from the AI
# service, all places and their moves from the database, with the role that can only read.
# It opens both connections itself, and closes them at the end.
#
#   scripts/launch-run.sh --out DIR                       # says what would run. Costs nothing
#   scripts/launch-run.sh --out DIR --max-usd 3 --go
#
# docs/runbooks/launch-day.md has the whole procedure.
set -eu

root=$(cd "$(dirname "$0")/.." && pwd)
search_port=${LAUNCH_SEARCH_PORT:-18017}
database_port=${LAUNCH_DATABASE_PORT:-15417}

launch() {
	(cd "$root/ai" && uv run --locked python -I ../evals/launch.py "$@")
}

# DIR counts from where this was started, and Python runs in ai/.
here=$(pwd)
count=$#
folder=no
while [ "$count" -gt 0 ]; do
	case $folder$1 in
	yes[!/-]*) set -- "$@" "$here/$1" ;;
	*) set -- "$@" "$1" ;;
	esac
	case $1 in
	--out | --places | --compare) folder=yes ;;
	-*) folder=no ;;
	esac
	shift
	count=$((count - 1))
done

case " $* " in
*" --go "*) ;;
*) # Nothing is asked, so nothing is opened.
	launch "$@"
	exit
	;;
esac
case " $* " in
*" --offline "*)
	launch "$@"
	exit
	;;
esac

# A release ends a connection. The run goes on when it is open again.
keep_open() {
	forward=
	trap 'kill $forward 2>/dev/null; exit' TERM
	while :; do
		kubectl "$@" >/dev/null 2>&1 &
		forward=$!
		wait "$forward" || true
		sleep 1
	done
}
keep_open -n travelamulet port-forward svc/ai "$search_port:8000" &
search=$!
keep_open -n platform port-forward pod/postgres-0 "$database_port:5432" &
database=$!
trap 'kill $search $database 2>/dev/null || true' EXIT
trap 'exit 130' INT TERM

tries=0
until curl -sf -m 2 -o /dev/null "http://127.0.0.1:$search_port/readyz" &&
	nc -z 127.0.0.1 "$database_port" 2>/dev/null; do
	tries=$((tries + 1))
	if [ "$tries" -gt 20 ]; then
		echo "The cluster does not answer. Is KUBECONFIG set?" >&2
		exit 1
	fi
	sleep 1
done

DATABASE_URL="postgres://travelamulet_reader@127.0.0.1:$database_port/travelamulet" \
	launch --url "http://127.0.0.1:$search_port" "$@"
