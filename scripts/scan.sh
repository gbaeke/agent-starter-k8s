#!/usr/bin/env bash
# Security scans (CODING_RULES.md §10): Semgrep on the code, Trivy on the dependencies, secrets, Dockerfile,
# Kubernetes manifests and the images given as arguments. Runs every scan, then fails if any of them failed.
#
#   scripts/scan.sh local/weather-agent:<tag> ...      (make scan builds the images and passes them)
#
# Fails on: any Semgrep finding; a HIGH or CRITICAL vulnerability that has a fix; a HIGH or CRITICAL
# misconfiguration; any secret. Accepted findings go in .trivyignore.yaml with a reason and an expiry date.
set -uo pipefail
cd "$(dirname "$0")/.."

# Pinned like everything else: a new scanner version can add findings, so upgrade it deliberately.
SEMGREP=semgrep/semgrep:1.189.0
TRIVY=aquasec/trivy:0.77.0
SEMGREP_RULES=(p/python p/security-audit p/secrets p/dockerfile p/javascript)

OUT=.build/scan
rm -rf "$OUT" && mkdir -p "$OUT"
failed=()

run() {  # run <name> <command...>: show the scan, remember a failure, keep going
  echo "== $1"
  "${@:2}" || failed+=("$1")
}

semgrep() { docker run --rm -v "$PWD:/src:ro" -w /src "$SEMGREP" semgrep scan --metrics=off --error --quiet "$@"; }
trivy() {
  docker run --rm -v "$PWD:/src:ro" -v agent-starter-trivy-cache:/root/.cache \
    -v /var/run/docker.sock:/var/run/docker.sock "$TRIVY" --quiet "$@" \
    --exit-code 1 --severity HIGH,CRITICAL --ignorefile /src/.trivyignore.yaml
}

# The manifests as Kubernetes gets them: the hardening lives in kustomize patches, so the files in
# deploy/k8s/base alone look less secure than they are. The base needs no generated secrets.
kubectl kustomize deploy/k8s/base > "$OUT/base.yaml" || exit 1
cp Dockerfile "$OUT/"

run "semgrep: code" semgrep "${SEMGREP_RULES[@]/#/--config=}" .
run "semgrep: manifests" semgrep --config=p/kubernetes "$OUT/base.yaml"
run "trivy: dependencies and secrets" trivy fs --scanners vuln,secret \
  --skip-dirs '**/.venv' --skip-dirs .build --skip-dirs 'deploy/k8s/overlays/*/generated' \
  --skip-files infra/generated.env /src
run "trivy: Dockerfile and manifests" trivy config "/src/$OUT"
for image in "$@"; do
  run "trivy: $image" trivy image --scanners vuln,secret --ignore-unfixed "$image"
done

if [ ${#failed[@]} -gt 0 ]; then
  printf 'scan: FAILED: %s\n' "${failed[@]}"
  exit 1
fi
echo "scan: OK"
