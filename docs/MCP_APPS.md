# MCP Apps: UI over MCP (spike)

Branch `spike/mcp-apps`. Question: can a tool's UI, delivered over MCP, be rendered in our own web UI, the way
ChatGPT or Claude render it? Answer: yes. A `get_weather` result shows as a forecast card above the answer.

## The standard

MCP Apps is the official MCP extension `io.modelcontextprotocol/ui` (SEP-1865, stable spec 2026-01-26). A tool
names a `ui://` resource in `_meta.ui.resourceUri`. The resource is an HTML page (`text/html;profile=mcp-app`).
The host runs it in a sandboxed iframe and talks to it with JSON-RPC over `postMessage`:

- `ui/initialize`: the View starts the handshake, and the host replies with its context (theme, size, locale).
- `ui/notifications/tool-input`: the host sends the tool's arguments.
- `ui/notifications/tool-result`: the host sends the tool's result.
- `ui/message`: the View posts a user message into the chat.
- `ui/notifications/size-changed`: the View reports its size.

Spec: <https://github.com/modelcontextprotocol/ext-apps>.

## How it flows here

In ChatGPT one program is the UI, the agent and the MCP client. Here those are three services, so the View is
passed along:

```
mcp-weather ──MCP──> agent ──A2A──> BFF ──SSE──> web UI (the host)
 ui:// resource       reads the HTML once at startup;   saves it   iframe + JSON-RPC
 + _meta on tool      after the tool returns, sends an  with the
                      "app" artifact: html, input,      turn
                      result (CallToolResult)
```

| Piece | Change |
| --- | --- |
| `mcp-weather/server.py`, `ui/forecast.html` | `@mcp.tool(app=AppConfig(resource_uri=...))` and a `ui://weather/forecast.html` resource. The View is plain JS with no SDK and no build step. |
| `agent/apps.py` | Finds tools with a View (`MCPAdapter` keeps `_meta` and `structuredContent`), reads the HTML at startup, and builds the `app` artifact. |
| `libs/common/a2a_client.py` | The `app` artifact becomes an `AgentEvent("app")`. |
| `bff/stream.py`, `store.py` | Adds an SSE `app` event. Views are saved in the agent message's `data.apps`, so they come back when a chat is reopened. |
| `bff/static/index.html` | The host: `mountApp()` answers `ui/initialize`, then sends `tool-input` and `tool-result`. It also handles `size-changed`, `ui/message` (sent as a normal user message), `ui/open-link` (https only) and `ping`. |
| `cli/smoke.py` | Checks that the approved turn returns the forecast View. |

The BFF does **not** talk to the MCP server: the agent is the MCP client and passes the HTML on.

## Verified

- `make check` passes, and so does `make smoke` on kind with both replicas.
- In the browser, the card renders live and from history. It sizes itself through `size-changed`. Its "Ask for
  the full week" button posts a user message through `ui/message`, and that turn returns a new card.

## Findings and open points

1. **Isolation differs from the spec.** The spec asks a web host for a sandbox *proxy* iframe on a separate
   origin. The spike uses `srcdoc` with `sandbox="allow-scripts"` and no `allow-same-origin`. That gives the
   View an opaque origin, so it can't read the page or its cookies, and can't call `/api`. The host also injects
   a CSP that blocks all network access. That is enough for a View that loads nothing. A View that declares
   `connectDomains` or `resourceDomains` needs the proxy: a second hostname, served with a real CSP header from
   the resource's `_meta.ui.csp`. In Kubernetes that means another ingress host, and later another DNS name on AKS.
2. **The agent can't tell whether its caller renders Views.** The `weather-reporting` skill asks for a table,
   so the answer repeats what the card shows. A prompt line saying "the web UI shows a card" doesn't help,
   because the CLI and the smoke test show no card. The caller should say so per request, for example as A2A
   message metadata or an A2A extension (`renders: ["text/html;profile=mcp-app"]`). The agent then adds a line
   to that turn's prompt and leaves out the table. This is the A2A counterpart of MCP's extension negotiation.
3. **Tools are loaded once at startup.** During `make up` the agent rolled out before `weather-mcp`. It loaded
   the old tool list without a View, and smoke failed until the agent restarted. That was already true for any
   tool change. Possible fixes: re-list tools when the server sends `list_changed`, or roll out MCP servers first.
4. **The HTML travels with every result.** It goes through the A2A task store and is saved in every agent
   message: about 6 KB here, capped at 200 KB in `apps.py`. The next step is to send only `resourceUri` and
   have the BFF serve the HTML from a cache keyed on URI and hash.
5. **Not built yet:**
   - `tools/call` from the View, and app-only tools (`visibility: ["app"]`). The browser has to reach the MCP
     server for these, and going through the agent would be awkward. The BFF should get its own MCP client, enforce
     visibility (only tools marked `"app"`) and later pass the user's identity on.
   - `ui/update-model-context`.
   - `fullscreen` and `pip` display modes, and theme variables.
6. **Approvals work unchanged.** The card arrives on the resumed turn, after the approval.

## Recommendation

Worth keeping. The plumbing is small (about 250 lines of code, plus the 150-line View and tests), and it's standard: the same `mcp-weather` UI also
works in ChatGPT, Claude and VS Code. Before merging, handle point 2 (the caller says it renders Views) and
point 4 (no HTML in every message). Add the sandbox proxy (point 1) when a View needs network access.
