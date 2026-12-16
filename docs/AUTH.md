# Authentication and authorization for A2A agents

How we would secure agents that talk A2A, in this repo and beyond. **Not implemented in this example**: today the
agent trusts anyone who can reach it inside the cluster, and chats belong to an anonymous browser cookie.

## What A2A defines, and what it leaves to you

A2A (spec 1.0) only says how an agent *advertises* authentication:

- The Agent Card lists `securitySchemes` (API key, HTTP bearer, OAuth 2, OpenID Connect, mutual TLS) and which
  are required, per agent or per skill.
- Credentials travel in HTTP headers (`Authorization: Bearer …`), never in the JSON-RPC payload. HTTPS is
  required in production.
- Authorization is the server's job. Extras: an extended Agent Card behind authentication, signed Agent Cards
  (JWS), the task state `TASK_STATE_AUTH_REQUIRED` for credentials needed mid-task, authenticated webhooks.

Who the caller is, on whose behalf it acts and what it may do is an architecture decision, made once for all
agents.

## Principles

1. **One identity provider, one identity per agent.** Entra ID for everything. Each agent has its own identity:
   an app registration today, an Entra Agent ID agent identity later (preview). On AKS, credentials come from
   workload identity federation: no secrets in pods.
2. **Two identities per call: the caller (actor) and maybe a user (subject).** Choose per hop:

   | Pattern | Token | Use for |
   |---|---|---|
   | App-only | client credentials / workload identity; subject = the calling agent | autonomous or scheduled work, calls that don't involve user data (models, telemetry, public APIs) |
   | On-behalf-of (OBO) | subject = the user, actor = the calling agent | anything a user started that reads or changes the user's data |

3. **Exchange tokens at every hop, never forward them.** Each token is valid for one audience only.
4. **Authorize in the agent, always.** Network policies, a mesh and a gateway (JWT check, rate limits, audit) are
   defence in depth, not a replacement. The agent validates issuer, audience, signature and expiry, maps app
   roles or scopes to skills, and **binds conversations and tasks to the principal**: a `contextId` or `taskId`
   is not a key.
5. **Authentication is not consent.** Human approval for sensitive actions stays a separate control.
6. **Keep the public Agent Card minimal**: schemes (OpenID Connect with Entra's metadata URL) and skills. Details
   go in the extended card; sign cards once agents discover each other through a registry.
7. **Make identity visible in telemetry**: the caller's app id (and a pseudonymised user id if allowed) on the
   spans. Never the token: exclude the `Authorization` header.

## On-behalf-of through the chain

With OBO the agent can never do more than the user may do, and the data source enforces it.

```
browser ──sign-in──▶ BFF             token 1: aud = BFF,            sub = user
BFF ──OBO──▶ Entra                   token 2: aud = weather-agent,  sub = user, actor = BFF
BFF ──A2A, Bearer token 2──▶ agent
agent ──OBO──▶ Entra                 token 3: aud = MCP server/API, sub = user, actor = agent
agent ──MCP, Bearer token 3──▶ MCP server ──▶ data source checks the user's own permissions
```

- The agent acts with the **overlap** of the user's rights and the agent's delegated scopes.
- OBO needs a confidential client; on AKS the agent proves it with its federated credential, no secret.
- Entra Agent ID's `AgentOnBehalfOfUser` tokens name both the user (subject) and the agent (actor), so audit logs
  and Conditional Access can tell "the user did it" from "the agent did it for the user".

What to get right:

- **Pauses.** User tokens live about an hour; an approval can wait for days. Don't store user tokens with the task:
  the approval is a new request with a fresh user token and a new OBO chain. Work that continues without the user
  needs app-only.
- **The model never sees a token.** Code around the agent attaches tokens to tool calls; they stay out of the
  prompt, state, checkpoints and traces, so a prompt injection can't exfiltrate them.
- **Consent along the chain.** Each middle hop needs delegated permission for the next (BFF → agent → MCP or
  Graph), usually admin consent; `knownClientApplications` avoids a consent screen per hop.
- **MCP** uses OAuth for authorization, so OBO to the MCP server's audience fits, and the server can do OBO again.

## Callers from Foundry

A Foundry agent calling an A2A endpoint can use an API key, its agent identity, the project's managed identity,
user delegation (`AgentOnBehalfOfUser`) or OAuth identity passthrough. An agent that accepts Entra tokens for its
own audience, with app roles for app-only callers and a delegated scope for OBO, works with all of them.

## Applied to this repo (if we built it)

1. Entra app registration `weather-agent`: app role `Agent.Invoke` (app-only callers: CLI, smoke tests, other
   agents) and delegated scope `access_as_user` (OBO).
2. Agent: token validation as ASGI middleware in front of the A2A routes, `securitySchemes` in the Agent Card,
   the caller's identity stored with each thread and mismatches refused. Check a2a-sdk's own hooks first.
3. BFF: Entra sign-in instead of the anonymous cookie (`OwnerCookie` in `bff/identity.py`), then OBO to the
   agent's scope.
4. Agent → MCP: app-only for `get_weather` (public data). A demo of OBO would add one user-bound tool, e.g. *"What's
   the weather where my next meeting is?"*: the MCP server reads the user's calendar through Microsoft Graph with an
   OBO token, then calls `get_weather`.
5. kind has no Azure workload identity: use a test app registration with a client secret there, or build this
   together with AKS.

## Sources

- [A2A specification 1.0](https://a2a-protocol.org/latest/specification/) and
  [enterprise features](https://a2a-protocol.org/latest/topics/enterprise-ready/)
- [Microsoft Entra Agent ID](https://learn.microsoft.com/entra/agent-id/what-is-microsoft-entra-agent-id) and
  [key concepts](https://learn.microsoft.com/entra/agent-id/key-concepts)
- [A2A authentication in Foundry Agent Service](https://learn.microsoft.com/azure/foundry/agents/concepts/agent-to-agent-authentication)
