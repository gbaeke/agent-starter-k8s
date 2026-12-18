# CLAUDE.md

Reference implementation: a Deep Agents weather agent served over A2A on Kubernetes (kind now, AKS later).
See README.md for the architecture and commands.

- **Follow `CODING_RULES.md` for every change.** Run `make check` after changing code, `make smoke` after
  changing anything that is deployed, and `make scan` after changing dependencies, the Dockerfile or manifests.
- Shared code goes in `libs/common`, never copied between services.
- **`main` is protected.** Work on a branch and open a pull request; it merges only when CI passes (`check`,
  `scan`, CodeQL). `make smoke` isn't in CI (it needs kind and the model key): run it locally before merging
  anything that is deployed.
- Versions are pinned; do not upgrade dependencies as a side effect of another change.

## Switching the live kind cluster to a branch

Spike branches (local, not merged): `spike/mcp-apps` (cards as MCP Apps, see its `docs/MCP_APPS.md`) and
`spike/a2ui` (cards as A2UI, see its `docs/A2UI.md`). "Switch to spike X" means: deploy that branch to the
running kind cluster.

```sh
git checkout <branch>             # commit or stash first; never carry changes across
make build kind-load deploy       # images of this tree, then apply and wait for the rollout
kubectl --context kind-weather rollout restart deploy/weather-agent -n weather
kubectl --context kind-weather rollout status deploy/weather-agent -n weather --timeout=300s
make smoke
```

- **Restart the agent after every deploy.** It reads its tools (and MCP Apps Views) once at start-up, and the
  rollout can start it before the new `weather-mcp`; it then keeps the old tool list.
- **A normal reload of the web UI gets the new page**: `index.html` and `app.js` are sent with
  `Cache-Control: no-cache`. A tab
  that loaded the page before that header existed (before commit "Web UI: a normal reload gets the new page")
  needs one Ctrl+Shift+R.
- Chats from the other branch stay, but show no card: each branch stores its cards under its own key.
