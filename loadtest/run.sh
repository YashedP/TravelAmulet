#!/usr/bin/env bash
# A load test in steps, against the cluster, that stops at the first step that misses its target.
#
#   loadtest/run.sh reads 5 10 20 40 80      requests a second
#   loadtest/run.sh asks 10 20 30 45 60      questions a minute
#   loadtest/run.sh warm 1                   each question once, before "asks"
#   loadtest/run.sh visit 1                  eight questions through the API
#   loadtest/run.sh new 1                    eight others, whose places nobody asked about yet
#
# Read docs/load-test.md first. The alerts of the monitoring stack must be silenced before this runs.
#
#   KUBECONFIG   the cluster
#   PROMETHEUS   address of the monitoring stack's Prometheus. Needed: it is what stops the test when
#                the machines, which others use too, get too busy
#   SECONDS_EACH length of a step, 75 by default. PAUSE between steps, 20 by default
set -euo pipefail

mix="${1:?usage: $0 reads|warm|asks|visit|new RATE...}"
shift
: "${PROMETHEUS:?set PROMETHEUS to the address of the monitoring stack}"
case "$mix" in
  reads) service=api limit_ms=1000 ;;
  asks | warm) service=ai limit_ms=3000 ;;
  visit | new) service=api limit_ms=3000 ;;
  *) echo "unknown mix: $mix" >&2; exit 2 ;;
esac
port="$(kubectl -n travelamulet get service "$service" -o jsonpath='{.spec.ports[0].port}')"
here="$(cd "$(dirname "$0")" && pwd)"
local_port=18099
work="$(mktemp -d)"
stop="$work/stop"

kubectl -n travelamulet port-forward "service/$service" "$local_port:$port" >/dev/null &
forward=$!
watcher=""
# Only the processes that this script started.
trap 'kill "$forward" $watcher $(cat "$work/k6" 2>/dev/null) 2>/dev/null || true; rm -r "$work"' EXIT
sleep 3

value() { curl -fsS -m 5 -G "$PROMETHEUS/api/v1/query" --data-urlencode "query=$1" | jq -r '.data.result[0].value[1] // "none"'; }

# Every 10 seconds: is the shared host nearly full, does the watchdog of the monitoring stack still
# get answers, and are all public pages of the house up?
guard() {
  local hot=0 host checker pages
  while sleep 10; do
    host="$(value 'max(proxmox_node_cpustat_cpu_percent)' || echo none)"
    checker="$(value 'min(gatus_suite_results_success)' || echo none)"
    pages="$(value 'min(probe_success)' || echo none)"
    if [[ "$host" != none ]] && awk "BEGIN{exit !($host > 0.85)}"; then hot=$((hot + 1)); else hot=0; fi
    if ((hot >= 3)); then echo "the host's processor is ${host} busy" >"$stop"
    elif [[ "$checker" == 0 ]]; then echo "the monitoring watchdog gets no answer" >"$stop"
    elif [[ "$pages" == 0 ]]; then echo "a public page is down" >"$stop"; fi
    if [[ -s "$stop" ]]; then kill -INT "$(cat "$work/k6")" || true; return; fi
  done
}
guard &
watcher=$!

for rate in "$@"; do
  from="$(date -u +%H:%M:%S)"
  k6 run --quiet --no-usage-report -e "MIX=$mix" -e "RATE=$rate" -e "SECONDS=${SECONDS_EACH:-75}" \
    -e "BASE=http://localhost:$local_port" -e "ORIGIN=${ORIGIN:-}" "$here/load.js" >"$work/out" 2>"$work/err" &
  echo $! >"$work/k6"
  wait $! || true
  rm "$work/k6"
  line="$(tail -n 1 "$work/out")"
  [[ "$line" == {* ]] || { cat "$work/err" >&2; exit 1; }
  jq -c --arg from "$from" --arg to "$(date -u +%H:%M:%S)" --arg host "$(value 'max(proxmox_node_cpustat_cpu_percent)')" \
    '. + {from: $from, to: $to, host_cpu: $host}' <<<"$line"
  if [[ -s "$stop" ]]; then echo "stopped: $(cat "$stop")"; exit 1; fi
  if [[ $mix == reads || $mix == asks ]] && jq -e --argjson limit "$limit_ms" '.p95_ms > $limit or .failed > 0.01 * .sent or .not_started > 0.05 * .sent' <<<"$line" >/dev/null; then
    echo "the target is missed at $rate"
    exit 0
  fi
  sleep "${PAUSE:-20}"
done
