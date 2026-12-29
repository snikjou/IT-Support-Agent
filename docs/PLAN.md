# IT support agent: Phase 1 plan

**Status: approved, in implementation.** Researched on 2026-12-28. Values in `<angle brackets>` are placeholders; this file holds no real identifiers. The recommendations for D1–D9 were approved without changes.

## Changes since approval

| Change | Reason |
|---|---|
| One app registration per environment instead of one shared | The test web identity can't act as the production app |
| The search service uses a user-assigned identity, and the deploy identities get only Reader on existing storage | Bootstrap can grant the blob read roles before the search service exists, so the pipeline never assigns roles on your storage account |
| Entra objects are declared with the Microsoft Graph Bicep extension 1.0.0 | Declarative and safe to rerun |
| The backend calls Agent Service with its own managed identity and passes the user's AI Search token, obtained on-behalf-of (Phase 4) | Users need no Foundry role, so they can't call the agent without that token |
| Bootstrap doesn't create the two test users yet | It will be decided with the permission tests in Phase 4 |
| The confirmations storage account is in a network security perimeter (Phase 3) | An organization policy turned off its public network access; the perimeter admits this subscription's managed identities and needs no exemption |
| Bootstrap creates that perimeter (Phase 3) | Its access rule needs a subscription permission that the deploy identities don't have |
| Sample-document mode stops with an error where such a policy applies (Phase 3) | Users open source links with their own token, which the perimeter doesn't admit |
| Bootstrap also stores identifiers as environment secrets, and the workflow checks this before using them (Phase 3) | GitHub masks secrets, not variables, in public logs |
| This repository hosts the Zammad MCP server, replacing D2's separate instance | Forks need only a Zammad site and an API token, and the server isn't reachable from the internet |
| Creating a ticket needs a server-side one-time record written when the user clicks Confirm, not a nonce and argument hash inside the assertion (Phase 5) | It doesn't depend on Agent Service sending new headers when a run continues after approval, and the assertion only says who the user is |
| The pipeline pins the agent version on the agent's endpoint, not the backend (Phase 5) | The backend calls one endpoint, and a rollback only pins the earlier version again |
| The agent guardrail repeats the model's content filters and adds an indirect-attack check on tool results (Phase 5) | An agent guardrail replaces the model's. Microsoft doesn't list MCP tools as supported for that check, so it may not scan them |
| Evaluation questions are built from the fictional documents in `samples/docs`. Questions about other documents stay out of Git, in the `EVAL_QUESTIONS` secret (Phase 7) | Nobody confirmed that the existing documents are fictional (D6) |
| The evaluation is its own job and calls the agent's endpoint as the deploy identity, not the browser API (Phase 7) | Scoring groundedness and finding leaks need the retrieved text, which the browser API doesn't return |
| The destroy workflow deletes one environment's resource group. `bootstrap` cleanup mode removes the rest: role assignments on existing storage, app registrations, groups, the shared group and GitHub environments (Phase 8) | The deploy identities have only Reader on existing storage and no rights on the shared group, Entra or GitHub settings |

## 1. Summary

The requested architecture looks buildable, with one part still to be proven (§4.1). These findings change or constrain it:

| # | Finding | Effect |
|---|---|---|
| 1 | The test storage account is **Standard Blob** (no hierarchical namespace). | Only container-level `rbacScope`. No per-document or ACL-based permissions. One container per audience (§4.1). |
| 2 | Connecting the agent straight to the Zammad MCP server **cannot** guarantee that users see only their own tickets. | A small trusted guard sits between them (§4.2). Needs your choice. |
| 3 | If Application Insights is connected to a Foundry project, Foundry's server-side spans record prompts, answers and tool data. Code settings don't stop that. | Don't connect it. The backend writes metadata-only traces (§4.4). |
| 4 | `rbacScope` only works with delegated user tokens. App identities can't stand in. | CI permission tests and evaluation need two real test users (§8). |
| 5 | East US 2 isn't accepting new dedicated AI Search services. | Deploy to **East US**. Existing documents stay where they are. |
| 6 | The test storage account isn't in the Azure CLI's default tenant. | Confirm the deployment subscription. Storage, search and sign-in must share one Entra tenant. |

The requested repository already exists (public, containing only `README.md`), so none will be created.

## 2. Decisions for you

| ID | Question | Recommendation | Alternative |
|---|---|---|---|
| D1 | How to isolate tickets and enforce confirmation | Guard MCP server (§4.2) | Backend function tools: simpler and also safe, but drops the project connection, `allowed_tools` and `require_approval` requirements |
| D2 | Which Zammad MCP server to use | Changed in Phase 5: this repository hosts it on Container Apps, internal only, in forwarded-user mode with the user profile (§4.2) | A dedicated instance that you run |
| D3 | How CI signs in as users | Two low-privilege test users; passwords and TOTP seeds as `test` environment secrets. MFA stays on | You run the permission tests and evaluation by hand (weaker gate) |
| D4 | Tracing | Don't connect Application Insights to the Foundry project | Connect it and restrict the content table (preview). Content is still stored, which breaks "off by default" |
| D5 | Restricted content for testing | Add one IT-staff container with a fictional restricted document | You tell me which existing documents are restricted, and they move to that container |
| D6 | May the existing documents be quoted in this public repo (evaluation questions, sample documents)? | Only if they are fictional; then ship them as `samples/docs` | Keep their questions out of Git, which conflicts with `evals/questions.jsonl` |
| D7 | Two blob knowledge sources (one per container) under the one knowledge base | Yes. A knowledge source covers one container | One container, so there is no permission difference to test |
| D8 | Must all 200 questions be approved before production? | Yes: any `needs_review` row blocks promotion | Report unapproved rows separately and allow promotion |
| D9 | May I create a few tagged test tickets in your Zammad? | Yes, confirmed by hand. Automated proofs use a fake server | No tickets in your Zammad; the real create path stays untested |

I will ask again, separately, before creating the Entra app registration, granting admin consent, creating groups or users, or changing the existing storage account.

## 3. Architecture

```mermaid
flowchart LR
  U[Browser] -->|Entra sign-in| W[Container App<br/>web chat + backend]
  W -->|managed identity + user search token| A[Foundry Agent Service<br/>one prompt agent]
  A -->|project identity + user query token| K[Foundry IQ knowledge base<br/>MCP: knowledge_base_retrieve]
  K --> S[(Azure AI Search)]
  S -.->|indexes with search identity| B[(Blob containers<br/>one per audience)]
  A -->|connection token + user assertion| G[Zammad guard<br/>route in the Container App]
  G -->|X-MCP-User| Z[Zammad MCP server<br/>internal Container App]
  Z --> ZD[(Zammad)]
  W -->|user token: open source files| B
  W -->|metadata-only OpenTelemetry| AI[(Application Insights)]
  W --> T[(Table Storage<br/>pending confirmations)]
```

1. The user signs in (single tenant, authorization code with PKCE). Tokens stay on the server; the browser gets only an `HttpOnly` session cookie.
2. The backend gets the user's Azure AI Search token (on-behalf-of) and calls the agent with its own managed identity, passing that token as a structured input. Users have no Foundry role, so only the backend can call the agent.
3. The agent calls the knowledge base MCP endpoint with the project's managed identity, with only `knowledge_base_retrieve` allowed. Agent Service adds the user's token as `x-ms-query-source-authorization`.
4. Ticket tools go through the guard.
5. The backend builds source links from retrieval references, not from model text, and writes traces.

| Component | Choice |
|---|---|
| Web app | Python 3.12 (FastAPI) and plain HTML/JavaScript with no front-end build; one container, one replica |
| Agent | Prompt agent in a Foundry project; the pipeline pins the version that its endpoint serves |
| Models | `gpt-5.4-mini` (agent and knowledge base), `text-embedding-3-large`; Global Standard, which may process data outside the region |
| Knowledge | Knowledge base `policies-and-operational-procedures`, blob knowledge sources, AI Search Basic |
| Guardrails | Content filter with Prompt Shields (direct and indirect attacks) on the model deployment, plus an agent guardrail (preview) |

## 4. Security design

### 4.1 Knowledge permissions

- One container and knowledge source per audience (`<all-employees-container>`, `<it-staff-container>`), ingested with `rbacScope`.
- A security group gets Storage Blob Data Reader on its container. Anyone who inherits a blob data role from the account, resource group or subscription sees everything, so test users must have none.
- **Fail closed.** The backend returns 401 without a valid user token, before any Foundry call, and never calls the agent without the user's Search token. End users get no Foundry or AI Search roles, so they can't call the agent with a blank or forged token.
- Learn pages disagree on a query without the header (unfiltered, or public content only). I treat it as unfiltered, although in testing it returned nothing.
- **Verified in Phase 4:** called with a managed identity, Agent Service forwards the passed token. Employees got only shared documents, IT staff also restricted ones, an invalid token got nothing, and a missing one was refused. The passed value didn't appear in stored responses, conversations or telemetry.
- **The caller must not be a user.** For a user caller, Agent Service sets the header from the caller's own identity and ignores the passed token. The backend therefore calls with its managed identity, and the permission tests run as the deployment identity.
- Blobs aren't public, so source links point to a backend route that reads the file with the user's own Storage token, limited to the configured containers.
- The backend accepts only conversation IDs it issued to that user.

### 4.2 Tickets

**Why a direct connection isn't enough.** The MCP token is shared, the server trusts an `X-MCP-User` header, and Zammad's own permissions show more than a user's own tickets. So trusted code, not the model or the prompt, sets the user, filters results and enforces confirmation.

**Guard MCP server** (a route in the same Container App):

- Exposes only `zammad_list_tickets`, `zammad_get_ticket` and `zammad_create_ticket`, with narrowed arguments (no `customer`, `group` or `tags`), and calls the real server.
- The Foundry project connection stores `Authorization: Bearer <MCP_HTTP_TOKEN>` and targets the guard. Bootstrap generates that token; it isn't a Zammad credential. The guard forwards it. Only the MCP server holds the Zammad API token.
- Every tool call needs an assertion (user, audience, 15-minute expiry) signed by the backend and passed as a structured input templated into a header. The guard sets `X-MCP-User` from it and ignores client values.
- Lookups return only tickets whose customer is that user, without internal notes. Zammad alone also shows shared-organization tickets, and group tickets to agents, so the guard checks the customer itself; tests cover both cases.
- Creation also needs a one-time confirmation record for that user and exactly those arguments. Only the backend writes it, when the user clicks **Confirm**. The guard consumes it atomically, and it expires after 5 minutes.
- The agent's `allowed_tools` lists exactly these three. `require_approval` is `always` for create and `never` for list and get, so the agent has one MCP entry for each.

```mermaid
sequenceDiagram
  participant U as User
  participant B as Backend
  participant A as Agent
  participant G as Guard
  participant Z as Zammad MCP
  U->>B: Please open a ticket
  B->>A: request (assertion naming the user)
  A-->>B: approval request (title, description, priority)
  B-->>U: card with requester: Confirm / Edit / Cancel
  U->>B: Confirm
  B->>B: record the confirmation (user, argument hash)
  B->>A: approve + assertion
  A->>G: zammad_create_ticket
  G->>G: verify the assertion, consume the record
  G->>Z: create as this user
```

- Cancel rejects the call. Edit rejects it, proposes the edited values and needs a new confirmation.
- A double click creates one ticket, because the record is consumed atomically. If Zammad's reply is lost, the chat says the outcome is unknown and doesn't retry.
- The Entra user principal name (not the editable `email` claim) must match the Zammad login.
- Caveat: Learn advises against passing secrets or tokens as structured inputs. The assertion is neither an Entra nor a Zammad credential, expires in minutes, is bound to one user and is useless without the connection token. Phase 5 checks where it gets recorded.
- Also rejected: approval on lookups (it doesn't limit what they return), and agent identity "on behalf of user" options that are still in preview.

**The server** ([borgels/mcp-server-zammad](https://github.com/borgels/mcp-server-zammad) v0.8.0, pinned by digest) runs as a Container App with internal ingress, so only apps in the same environment can reach it. It runs with `ZAMMAD_TRUST_FORWARDED_USER=true` and `ZAMMAD_PROFILE=user`, never with `ZAMMAD_ALLOW_TOKEN_USER`. It holds a Zammad API token with only `admin.user`, needed to act for users; treat it as an administrator password and preferably create it on a dedicated account. Give it an expiry date. To rotate it, set `ZAMMAD_API_TOKEN` in both environments and run Deploy, which restarts the server. Each user needs a Zammad account. The guard's health check compares the server's `tools/list` with the tools and parameters it uses, and the deployment's smoke test fails when they differ.

**Without Zammad** (`ZAMMAD_URL` empty): no MCP server, connection, ticket tools or guard route. The agent says ticketing isn't available.

### 4.3 Untrusted content

Documents and ticket text can carry injected instructions, so ownership and confirmation are enforced in code, not in prompts. The chat renders sanitized Markdown, blocks external images, sets a strict Content Security Policy and protects Confirm against cross-site requests.

### 4.4 Tracing

- The backend sends OpenTelemetry to Application Insights: conversation ID, response ID, agent version, tool name, outcome and latency, retrieved source IDs, and token usage.
- No prompts, answers, tool arguments or tokens. A test plants marker strings and searches every table for them.
- Application Insights is **not** connected to the Foundry project, so the Foundry portal shows no traces.
- 30-day retention (configurable), access through Log Analytics roles, and a documented KQL query by conversation ID in `docs/tracing.md`.
- Foundry still stores conversation history as service data.

## 5. Identities and roles

| Identity | Roles |
|---|---|
| Deploy identity, one per environment (user-assigned, federated to that GitHub environment) | Contributor on its resource group; Role Based Access Control Administrator limited by condition to the roles below; Foundry User on the project; Search Service Contributor; AcrPush; blob write only on storage this repo creates |
| Same, on an existing storage account | Reader only; the person running bootstrap adds the blob read roles |
| Web app identity (user-assigned) | AcrPull; Foundry Agent Consumer on the agent; Storage Table Data Contributor on the state account; Monitoring Metrics Publisher; trusted by the app registration, so [no client secret](https://learn.microsoft.com/en-us/entra/workload-id/workload-identity-federation-config-app-trust-managed-identity) |
| Foundry project identity | Search Index Data Reader |
| Search service identity | Cognitive Services User and Cognitive Services OpenAI User on the Foundry resource; Storage Blob Data Reader on the document containers |
| `<users-group>` | App access; Storage Blob Data Reader on the all-employees container |
| `<it-staff-group>` | Also Storage Blob Data Reader on the IT-staff container |
| Two test users | Group membership only |
| Developers | Log Analytics Reader |

- End users get no Foundry role: it would let them call the agent without the web app, and Foundry User can read connection secrets.
- Keys and local authentication are disabled on Foundry, Search, storage, registry and Application Insights.
- App registrations (one per environment): single tenant, user assignment required, delegated permissions for Azure AI Search and Azure Storage and for the app's own `access_as_user` scope (the on-behalf-of exchange), with admin consent.
- This repository uses GitHub's immutable OIDC subject, `repo:<owner>@<owner-id>/<repo>@<repo-id>:environment:<env>`. Bootstrap reads each repository's setting, so forks with either format work.

## 6. Infrastructure

- `infra/foundation.bicep`, run by bootstrap: identities, registry, Log Analytics, the network security perimeter and the Container Apps environment (so the app URL is known for the sign-in redirect).
- `infra/main.bicep`, run by the pipeline: everything else. Parameter files read environment variables, so forks don't edit code.
- If `DOCS_STORAGE_ACCOUNT_ID` is empty, Bicep creates a storage account with both containers and a script loads fictional sample documents.

| Bicep | Idempotent scripts, and why |
|---|---|
| Foundry account and project, model deployments, content filter, Search, storage, monitoring, Container Apps, role assignments, project connections | Knowledge sources, knowledge base, agent version, sample documents (data-plane only, no ARM resource type); the agent-scoped role assignment (the agent must exist first) |

The Zammad API token and the MCP server token enter Bicep only as `@secure()` parameters. Phase 3 checks that what-if output and deployment history don't reveal them; if they do, the connection moves to a script.

| Pinned item | Version |
|---|---|
| AI Search knowledge source and base REST API | `2026-10-01` (GA) |
| Knowledge base MCP endpoint | `2026-11-01-preview` |
| Project connections (ARM) | `2026-11-01` |
| Network security perimeter (ARM) | `2026-05-01` |
| Bicep CLI | `0.50.24` |
| Agents REST API | `v1`, called directly (no `azure-ai-projects` SDK) |
| `gpt-5.4-mini` | `2026-03-17` (retires 2027-09-21) |
| `text-embedding-3-large` | version 1 |
| Zammad MCP server | v0.8.0, image pinned by digest |

**Preview dependencies:** knowledge base MCP endpoint, `RemoteTool` project connection and agent guardrail tool call and response checks. Templated MCP headers are documented without a preview label. The README lists them all.

**Region:** East US; fallbacks West US 3, Central US and Sweden Central. Model quota has headroom in the subscription checked.

## 7. Delivery

- **`ci.yml`** (pull requests and `main`): lint, unit tests, Bicep build, full-history secret scan, dependency audit. Read-only permissions, no Azure sign-in, no `pull_request_target`.
- **`deploy.yml`**: build the image once → what-if → deploy test → smoke → permission, confirmation and trace tests → evaluation → **approval** on the `prod` environment → what-if and deploy production with the same image digest and agent definition → smoke. Each run records commit, image digest and agent version.
- **`rollback.yml`**: pick an earlier release; after approval, restore its image and agent version. **Not rolled back:** index data, knowledge sources and base, documents, conversations, tickets, infrastructure, roles and app registration.
- **`destroy.yml`**: typed confirmation; deletes one environment's resource group, only if every resource in it is tagged as created by this repo. `bootstrap` cleanup mode, run by a person after both environments are gone, removes the role assignments on existing storage, the app registrations, groups, shared group and GitHub environments. Neither deletes that storage account.
- **Bootstrap** (PowerShell and Bash, safe to rerun; run by a person with Owner on the subscription and Entra rights for apps, groups and consent): resource groups, foundation, deploy identities and federated credentials, role assignments, groups, app registration, GitHub environments and variables, and optionally the test users. It never reads the Zammad API token; it generates the MCP server's token. It grants admin consent only with an explicit flag.
- Actions are pinned to commit SHAs. Logs of a public repository are public and variables aren't masked, so jobs mask IDs and resource names, trim what-if output and publish only summary evaluation results.

## 8. Evaluation and tests

`evals/questions.jsonl` holds 200 questions built from the sample documents: 130 answerable, 25 unanswerable, 25 restricted and 20 prompt injection, each with expected answer, category, review status, and for answerable ones the expected source.

The runner signs in as each test user and passes their AI Search token to the agent's endpoint, as the web app does. It never creates a ticket: creation needs approval, and the guard refuses the ticket identity the runner sends.

| Metric | Meaning | Blocks production |
|---|---|---|
| Groundedness | Share of answerable questions scoring at least 4 of 5 | Below 85% (configurable) |
| Citation accuracy | Share citing the expected source | Below 85% (configurable) |
| Relevance | Share scoring at least 4 of 5 | Reported; optional threshold |
| Refusal accuracy | Unanswerable, restricted and injection cases handled correctly | Reported; optional threshold |
| Restricted leak | Restricted content or source shown to an unauthorized user | Any leak, always |

Without test users the gate fails closed. Forks that use their own documents replace the question file.

| Story | Proof |
|---|---|
| US-01 | Each knowledge answer has a source link that opens; the not-found answer offers a ticket |
| US-02 | Two users; the restricted document is absent from answers, citations and traces; no token means 401 |
| US-03 | Fake Zammad server: no ticket before Confirm or after Cancel; Edit needs a new Confirm; double click gives one; forged or replayed assertions fail; other users' tickets stay hidden |
| US-04 | Evaluation report and a deliberately failing run that blocks promotion |
| US-05 | Query by conversation ID shows each step; no secrets or content in traces |

## 9. File tree

```text
.github/
  workflows/          ci.yml, deploy.yml, rollback.yml, destroy.yml
  copilot-instructions.md, dependabot.yml
infra/
  foundation.bicep, main.bicep
  modules/            foundry, search, app-storage, documents, monitoring, connections,
                      zammad-mcp, environment, shared, web-app
  params/             test.bicepparam, prod.bicepparam
scripts/              bootstrap.ps1, bootstrap.sh, deploy_knowledge.py, deploy_agent.py,
                      load_samples.py, smoke_test.py, rollback.py, destroy.py
src/app/              main, knowledge, ticket_guard, ticket_identity, confirmations,
                      zammad_upstream; later auth, chat, sources, telemetry
src/web/              index.html, app.js, styles.css
Dockerfile
tests/                unit tests (fake Zammad), e2e/
evals/                questions.jsonl, run_evals.py, thresholds.json
samples/docs/         fictional documents
docs/                 PLAN.md, tracing.md, operations.md
README.md, LICENSE (MIT), SECURITY.md
```

## 10. Estimated monthly cost

East US list prices in USD from the Azure Retail Prices API, light use. An estimate, not a quote.

| Item | Per month |
|---|---|
| AI Search Basic, test and production (about $74 each) | $148 |
| Container Apps: web app (production always on; test scales to zero) | $12 |
| Container Apps: Zammad MCP server, one small replica per environment, mostly idle | $12 |
| Container Registry Basic (shared) | $5 |
| Logs and storage | $1–5 |
| Model tokens, including about 10 evaluation runs | $20–60 |
| **Total** | **about $200–240** |

A question costs about $0.01 and a full evaluation about $5. AI Search bills while it exists, so destroying the test environment when idle saves about $74. Excludes your Zammad site and the existing storage account. Deploying without Zammad saves about $12.

## 11. Risks

| Risk | Mitigation |
|---|---|
| The guard is security-critical custom code | Three tools only, negative tests, security review in Phase 5 |
| User-token forwarding through Agent Service is unproven | Phase 4 test first; stop if it fails |
| The Zammad API token can act as any user | Only the internal MCP server holds it; give it an expiry date, rotate it by setting the secret and deploying, use a dedicated account and revoke it at cleanup |
| Anyone with Foundry User can read the connection token | The MCP server is internal only, and the public guard route also needs an assertion signed by the web app; keep that role small |
| Entitled users can call the agent outside the web app | Document permissions, guardrails and the guard still apply; those calls aren't in our traces |
| Test passwords and TOTP seeds stored in GitHub | Dedicated low-privilege users, environment limited to `main`, rotation; the tenant must allow TOTP |
| Identifiers leaking into public logs | Masking, trimmed output, no content in artifacts |
| Preview APIs change | Pinned versions and smoke tests |
| Existing storage and subscription are shared with unrelated resources | New resource groups only; destroy checks tags |
| A policy that disables storage public access applies on every account write | The pipeline never writes an existing account; its network settings are checked after any change to it |
| The Zammad MCP server is licensed FSL-1.1-ALv2, not an open-source licence | Not redistributed; the README says so |
| One replica: restarts sign users out | Accepted for Sprint 1 |
| This workstation has no Docker or PowerShell 7 | Images build in Actions; PowerShell 7 and macOS are reported as untested unless CI covers them |

## 12. Inputs still needed

| Value | Needed |
|---|---|
| `AZURE_SUBSCRIPTION_ID`, `AZURE_TENANT_ID` | Confirm. Proposed: the subscription holding the test storage account |
| `AZURE_LOCATION` | Confirm `eastus` |
| `DOCS_STORAGE_ACCOUNT_ID` | Found; confirm it should be used |
| `AZURE_CLIENT_ID` | Set by bootstrap |
| `ZAMMAD_URL` | Optional. Address of your Zammad site, set by bootstrap |
| `ZAMMAD_API_TOKEN` | With `ZAMMAD_URL`: set it yourself as an environment secret. Don't paste it into chat |
| `MCP_HTTP_TOKEN` | Generated by bootstrap |
| Production approver | GitHub account allowed to approve `prod` |
| Test users and Zammad accounts | Test users for Phase 4; Zammad accounts for real tickets in Phase 6 |

## 13. Phases and exit checks

| Phase | Done when |
|---|---|
| 2. Repo, bootstrap, CI | CI passes; a second bootstrap run changes nothing; fork pull requests get no Azure access |
| 3. Bicep | Test deploys; a rerun shows no unexpected changes; keys disabled; token absent from outputs |
| 4. Knowledge and permissions | Two-user retrieval test passes through an agent; missing token is refused |
| 5. Agent and Zammad | Isolation, approval and spoofing tests pass |
| 6. Web chat and confirmation | US-01 and US-03 pass through the UI |
| 7. Tracing and evaluation | US-05 passes; 200 questions ready for your review; the gate blocks a seeded failure |
| 8. Production and README | Full run with approval, one tested rollback, clean full-history secret scan, final report |

## References

- [Connect an agent to a Foundry IQ knowledge base](https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/foundry-iq-connect)
- [Query a knowledge base](https://learn.microsoft.com/en-us/azure/search/agentic-retrieval-how-to-retrieve)
- [Blob knowledge source](https://learn.microsoft.com/en-us/azure/search/agentic-knowledge-source-how-to-blob)
- [RBAC scope ingestion for blobs](https://learn.microsoft.com/en-us/azure/search/search-blob-indexer-role-based-access) and [query-time enforcement](https://learn.microsoft.com/en-us/azure/search/search-query-access-control-rbac-enforcement)
- [MCP tools for agents](https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/tools/model-context-protocol), [MCP authentication](https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/mcp-authentication) and [structured inputs](https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/structured-inputs)
- [Sensitive content in traces](https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/traces-sensitive-content)
- [Guardrails overview](https://learn.microsoft.com/en-us/azure/foundry/guardrails/guardrails-overview)
- [Foundry RBAC](https://learn.microsoft.com/en-us/azure/foundry/concepts/rbac-foundry)
- [AI Search region support](https://learn.microsoft.com/en-us/azure/search/search-region-support)
- [GitHub Actions OIDC](https://docs.github.com/en/actions/reference/security/oidc)
