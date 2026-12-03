#!/usr/bin/env bash
# Runs a CronJob once, now, waits for it and prints its log. Extra NAME=VALUE pairs override env vars.
#   usage: scripts/run-job.sh <kube-context> <namespace> <cronjob> [NAME=VALUE ...]
set -euo pipefail
CTX=${1:?context} NS=${2:?namespace} CRON=${3:?cronjob}
shift 3
K=(kubectl --context "$CTX" -n "$NS")
JOB="$CRON-$(date +%Y%m%d%H%M%S)"

env_json=$(for pair in "$@"; do
  [[ $pair == *=* ]] || { echo "not NAME=VALUE: $pair" >&2; exit 1; }
  jq -n --arg name "${pair%%=*}" --arg value "${pair#*=}" '{name: $name, value: $value}'
done | jq -s .)

"${K[@]}" create job "$JOB" --from="cronjob/$CRON" --dry-run=client -o json \
  | jq --argjson env "$env_json" '.spec.ttlSecondsAfterFinished = 600
      | .spec.template.spec.containers[0].env = ((.spec.template.spec.containers[0].env // []) + $env)' \
  | "${K[@]}" apply -f - >/dev/null
echo "== job $JOB $*"

# Wait for whichever comes first: complete or failed.
"${K[@]}" wait --for=condition=complete "job/$JOB" --timeout=600s >/dev/null 2>&1 &
done_pid=$!
"${K[@]}" wait --for=condition=failed "job/$JOB" --timeout=600s >/dev/null 2>&1 &
fail_pid=$!
wait -n "$done_pid" "$fail_pid" || true
kill "$done_pid" "$fail_pid" 2>/dev/null || true

"${K[@]}" logs "job/$JOB" --all-containers | grep -v ' logger=httpx' || true
status=$("${K[@]}" get job "$JOB" -o jsonpath='{.status.succeeded}')
[ "$status" = "1" ] || { echo "job $JOB failed"; exit 1; }
