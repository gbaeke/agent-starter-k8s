#!/usr/bin/env bash
# Security scans (CODING_RULES.md §10): Semgrep on the code, Trivy on the dependencies, secrets, Dockerfile,
# Kubernetes manifests and the images given as arguments. Runs every scan, then fails if any of them failed.
#
#   scripts/scan.sh local/weather-agent:<tag> ...      (make scan builds the images and passes them)
#
# Fails on: any Semgrep finding; a HIGH or CRITICAL vulnerability that has a fix; a HIGH or CRITICAL
# misconfiguration; any secret. Accepted findings go in .trivyignore.yaml with a reason and an expiry date.
# First, the canary (scripts/scan-canary/): known-bad files that must produce findings, so a scan that
# silently checks nothing (no rules, no vulnerability database, wrong paths) fails instead of passing.
set -uo pipefail
cd "$(dirname "$0")/.."

# Pinned like everything else: a new scanner version can add findings, so upgrade it deliberately.
SEMGREP=semgrep/semgrep:1.189.0
TRIVY=aquasec/trivy:0.77.0
# p/javascript has no rules for the DOM (innerHTML, document.write); r/javascript.browser does.
SEMGREP_RULES=(p/python p/security-audit p/secrets p/dockerfile p/javascript r/javascript.browser)
CANARY=scripts/scan-canary

OUT=.build/scan
rm -rf "$OUT" && mkdir -p "$OUT"
failed=()

run() {  # run <name> <command...>: show the scan, remember a failure, keep going
  echo "== $1"
  "${@:2}" || failed+=("$1")
}

semgrep() { docker run --rm -v "$PWD:/src:ro" -w /src "$SEMGREP" semgrep scan --metrics=off --quiet "$@"; }
trivy() {
  docker run --rm -v "$PWD:/src:ro" -v agent-starter-trivy-cache:/root/.cache \
    -v /var/run/docker.sock:/var/run/docker.sock "$TRIVY" --quiet "$@" --severity HIGH,CRITICAL
}
gate() { trivy "$@" --exit-code 1 --ignorefile /src/.trivyignore.yaml; }

# expect <expected ids...> < scanner JSON: every id must appear (Semgrep check ids end with the rule
# name; Trivy reports vulnerability ids for dependencies, so "vulnerability" stands for any of them).
expect() {
  python3 -I -c '
import json, sys
d = json.load(sys.stdin)
found = {r["check_id"].rsplit(".", 1)[-1] for r in d.get("results", [])}
for r in d.get("Results") or []:
    found |= {m["ID"] for m in r.get("Misconfigurations") or []}
    found |= {"vulnerability"} if r.get("Vulnerabilities") else set()
missing = [i for i in sys.argv[1:] if i not in found]
print("   missing: " + ", ".join(missing) if missing else "   all expected findings")
sys.exit(1 if missing else 0)' "$@"
}
canary_semgrep() {
  local rc=0
  semgrep --json "${SEMGREP_RULES[@]/#/--config=}" "$CANARY/bad.py" "$CANARY/bad.js" | expect \
    subprocess-shell-true avoid-pickle disabled-cert-validation eval-detected insecure-innerhtml || rc=1
  semgrep --json --config=p/kubernetes "$CANARY/pod.yaml" | expect privileged-container || rc=1
  return $rc
}
canary_trivy() {
  trivy fs --scanners vuln,misconfig --format json "/src/$CANARY" | expect vulnerability KSV-0017
}

run "canary: semgrep" canary_semgrep
run "canary: trivy" canary_trivy

# The manifests as Kubernetes gets them: the hardening lives in kustomize patches, so the files in
# deploy/k8s/base alone look less secure than they are. The base needs no generated secrets.
kubectl kustomize deploy/k8s/base > "$OUT/base.yaml" || exit 1
cp Dockerfile "$OUT/"

run "semgrep: code" semgrep --error "${SEMGREP_RULES[@]/#/--config=}" .
run "semgrep: manifests" semgrep --error --config=p/kubernetes "$OUT/base.yaml"
run "trivy: dependencies and secrets" gate fs --scanners vuln,secret \
  --skip-dirs '**/.venv' --skip-dirs .build --skip-dirs "$CANARY" \
  --skip-dirs 'deploy/k8s/overlays/*/generated' --skip-files infra/generated.env /src
run "trivy: Dockerfile and manifests" gate config "/src/$OUT"
for image in "$@"; do
  run "trivy: $image" gate image --scanners vuln,secret --ignore-unfixed "$image"
done

if [ ${#failed[@]} -gt 0 ]; then
  printf 'scan: FAILED: %s\n' "${failed[@]}"
  exit 1
fi
echo "scan: OK"
