# A2UI: tool results as cards (spike)

Branch `spike/a2ui`, from `main`, separate from the MCP Apps spike (`spike/mcp-apps`). The question was
whether a `get_weather` result can show as a card in our web UI with [A2UI](https://a2ui.org) v1.0 over A2A.
It can. The card renders live and from history, and its button starts a new turn. The model also stops
repeating the numbers as a table, because the agent knows in each turn whether the client shows cards.

## The standard

A2UI describes a UI as JSON: components from a catalog the client trusts (here the basic catalog: Card,
Row, Column, List, Text, Button and more) plus a data model. No code travels. The client draws the components
with its own widgets. Over A2A it is an extension (`https://a2ui.org/a2a-extension/a2ui/v1.0`):

- **The client says, in every message, which catalogs it can draw.** It does so in `message.metadata.a2uiRendererCapabilities`.
  An agent sends A2UI only in reply to such a message.
- **A2UI travels in data parts** of type `application/a2ui+json`. Each part holds a list of A2UI messages:
  `createSurface`, `updateComponents` and `updateDataModel`.
- **A click comes back as an `action`**, in a data part of the same type.

## Not generative UI

The model never writes A2UI. The card is a fixed template in the agent's config folder
(`agent/agents/weather/ui/forecast.json`), mapped to the tool in `agent.toml`:

```toml
[a2ui]
get_weather = "ui/forecast.json"
```

The tool's structured result is the surface's data model as it comes. The template binds to it with JSON
Pointers (`{"@path": "/location/name"}`, and `formatString` for lines such as
`"${min_c}° / ${max_c}°"` inside the list of days). A new card is a new template file, not new code.

## How it flows

```
web UI ──A2A message + a2uiRendererCapabilities──> agent ──MCP──> mcp-weather
       <──A2A artifact "a2ui": application/a2ui+json──      (plain tool result)
 renderer draws the surface; a click sends its userMessage + the A2UI action
```

| Piece | Change |
| --- | --- |
| `libs/common/a2ui.py` | Constants (extension URI, MIME type, basic catalog), `renderer_capabilities()` and `accepts()`. |
| `libs/common/a2a_client.py` | `Extras` (message metadata and data parts) on `send`. An A2UI artifact becomes an `a2ui` event. |
| `agent/cards.py` | Loads the templates at startup and builds the surface messages from a tool result. Adds `card_note` to the system prompt in turns whose client shows cards. |
| `agent/executor.py` | Reads the capabilities from each message, passes them as the LangGraph run context, and sends an `a2ui` artifact after a tool with a template returns. |
| `agent/main.py` | The Agent Card advertises the extension. |
| `bff/stream.py`, `store.py`, `main.py` | Every message carries the capabilities. A card's action is checked and sent as a data part. Cards go out as an SSE `a2ui` event and are saved in the agent message's `data.cards`. |
| `bff/static/index.html` | Draws cards with the official renderer: `@a2ui/web_core` (v1.0 processor and basic catalog) plus `@a2ui/lit` (`<a2ui-surface>`). A button's `userMessage` becomes the user's message, with its action attached. |
| `cli/smoke.py` | The approve turn says it draws A2UI and must get one card. The CLI itself doesn't, so it gets none. |

## Verified

- `make check` passes, and so does `make smoke` on kind with both replicas.
- In the browser:
  - The card renders live and from history.
  - "Ask for the full week" posts "What's the 7-day forecast for Ghent, Belgium?", and that turn returns a seven-day card.
  - With the card on screen, the answer is a short interpretation, not a table.

## Findings

1. **The official renderer runs without a build step, but that isn't documented.** The page imports
   `@a2ui/web_core@0.18.0/v1_0` and `@a2ui/lit@0.17.1` from esm.sh, which resolves their dependencies (Lit,
   zod and signals). The package versions don't follow the protocol: v1.0 lives in `web_core`'s `v1_0` export,
   and `@a2ui/lit` has no `v1_0` export (its root `<a2ui-surface>` is version-agnostic). For production,
   vendor a bundle or add a build step rather than load code from a CDN at runtime.
2. **Telling the agent about cards is part of the standard.** That was the main open point of the MCP Apps
   spike. Because the client says in each message that it draws A2UI, the agent sends cards only when they can
   be shown. A small middleware adds `card_note` to the system prompt in exactly those turns.
3. **The card doesn't look like our page yet.** The basic catalog's default styles show a grey card in the
   renderer's own fonts. Our accent colour didn't take through the CSS variables we tried. Theming is the next
   thing to work out. It is also what A2UI promises: native-looking UI, unlike an iframe.
4. **The raw tool result shows unformatted.** Values such as `9.6 °C` and ISO dates come straight from the
   data model. The basic catalog has `formatNumber` and `formatDate`, which the template could use. Not tried.
5. **The UI belongs to the agent, not the tool.** In MCP Apps the MCP server ships the card. Here the agent's
   config does. That fits agent-driven UI and needs nothing from the MCP server, but the card doesn't come
   with the tool to other MCP hosts.
6. **Actions aren't routed yet.** The agent uses the button's `userMessage` as the user's text and ignores
   the action itself. An agent could handle known action names directly, without the model.
7. **Lighter and safer than MCP Apps.** No HTML or script travels, so there's no sandbox to build and no
   second origin. A card is about 3 KB of components plus its data, saved with each message.
8. **The Python SDKs aren't used.** `a2ui-agent-sdk` and `a2ui-a2a` exist, but plain dicts were enough, and
   their examples still show v0.9. The templates get only a minimal check at startup (a `root` component).
   Validating them against the v1.0 JSON schema in a test would be a cheap next step.

## Compared with the MCP Apps spike

| | MCP Apps | A2UI |
| --- | --- | --- |
| Who owns the card | The MCP server (HTML page) | The agent's config (JSON template) |
| What travels | A whole HTML page per result | Components plus data, no code |
| Rendering | Sandboxed iframe, the page's own look | Native components, the host's look (once themed) |
| Client says it can show cards | Not over A2A (open point) | Yes, per message (A2A extension) |
| Works in other hosts | ChatGPT, Claude, VS Code (MCP hosts) | Apps with an A2UI renderer; Gemini Enterprise speaks 0.9.1 today, moving to 1.0 |
| Build effort here | Host protocol by hand (~90 lines JS) | Official renderer from a CDN (~40 lines JS) |
