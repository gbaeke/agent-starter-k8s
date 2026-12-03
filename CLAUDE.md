# CLAUDE.md

Reference implementation: a Deep Agents weather agent served over A2A on Kubernetes (kind now, AKS later).
See README.md for the architecture and commands.

- **Follow `CODING_RULES.md` for every change.** Run `make check` after changing code and `make smoke` after
  changing anything that is deployed.
- Shared code goes in `libs/common`, never copied between services.
- Versions are pinned; do not upgrade dependencies as a side effect of another change.
