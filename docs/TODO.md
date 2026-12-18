# To do

Open work, most important first. Done items are removed (git history has them); decisions go in the README or
in the plan they belong to.

## Next

- **A second agent that calls this one over A2A**, e.g. a small trip planner that asks the weather agent. Shows
  what "addressable over A2A" buys, and gives a multi-agent trace in Application Insights and Foundry.
- **Evaluation in Foundry** (paused). Two parts: a trace-based evaluation of the agent's recent traces
  (task completion, tool use, coherence), optionally on a schedule; and `make eval`, a fixed set of test
  questions with expectations, run against the agent and scored in Foundry, to compare versions and later gate
  CI. Use the `gpt-6-luna` deployment as judge. Not available for external agents: human evaluation, red teaming.

## AKS

A cheap first version runs (README, "On AKS, through AI Gateway"). Still to do from [AKS.md](AKS.md):
Flexible Server, Key Vault, more nodes, and sign-in for the public web UI.

- **Answer its open questions**: region and DNS name; public internet or internal only; budget for General
  Purpose PostgreSQL and 3–4 nodes.
- **Turn off local auth on the Foundry account** (`disableLocalAuth`). On AKS the model is already reached only
  through AI Gateway with workload identity; kind still uses the key.
- **Telemetry exporter with Entra auth** (`azure_monitor_exporter_credential`) instead of the connection string
  alone, once workload identity is there.

## Kubernetes

- **NetworkPolicies on PgBouncer** (only the services may reach it). The weather namespace has them on AKS
  (`deploy/k8s/overlays/aks/network-policies.yaml`); kind's network doesn't enforce them.

## Observability

- **Database spans** (optional): psycopg 3 (checkpointer, BFF store) and asyncpg (A2A task store) aren't
  instrumented by the distro. Useful but busy: the checkpointer writes several times per turn.
- **Span link across an approval** (optional): let the approved half of a turn link to the trace that stopped
  at the approval, by storing the trace context with the A2A task. Check first whether Foundry shows links.
- **Remove the `on_interrupt` / `on_resume` log filter** in `agent/telemetry.py` once microsoft-opentelemetry
  implements those LangGraph callbacks (it doesn't in 1.6.1).

## Out of scope for this example

- **Authentication and authorization** (A2A endpoint, sign-in in the BFF, on-behalf-of to the agent and its
  tools): too large a topic for this example. The approach is written down in [AUTH.md](AUTH.md).
