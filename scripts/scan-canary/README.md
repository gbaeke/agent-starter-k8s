# Scan canary

Deliberately bad code and configuration. `scripts/scan.sh` scans this folder first and fails unless every
expected finding shows up: a scan that finds nothing here is broken (no rules, no vulnerability database,
wrong paths), not clean. The normal scans skip this folder. Never import or deploy anything from it.
