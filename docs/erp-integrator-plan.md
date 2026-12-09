# ERP Integrator: plan v2

> **Status:** approved direction, 2026-12-04. v2 folds in the Business Central setup ([bc-setup-handoff.md](bc-setup-handoff.md)), the PM review of v1, and the Agent Framework upgrade test. The stubbed graph in `pipeline/` (sequential, fan-out/fan-in, group chat, HITL; proven locally and hosted) is the skeleton this plan builds on.
>
> **What changed since v1:**
> - Business Central is live, in the same Entra tenant as Foundry. There's no tenant move, and nothing touches Goodall Automation.
> - "Us" is **CRONUS USA, Inc.** (BC's demo company), not Northwind.
> - The package-tracking gap is confirmed (Dec 5): the field is in the tables but not in API v2.0. How the demo uses it is open (§14).
> - Business Central MCP works from our own code with a narrow read-only configuration (auth option 2, Dec 5).
> - We're on agent-framework-core 1.26, and the review panel uses `GroupChatBuilder`.
> - Phase 0 is split. Submission time is budgeted.
> - The GitHub PAT is fine-grained. Email depends on getting a mailbox.

## 1. The pitch

When a new 3PL partner signs on, an integration engineer spends days turning the partner's API contract into a working ERP integration:
1. Read the contract and map the partner's fields to the ERP.
2. Write the endpoints and test them.
3. Chase the partner through their testing.
4. Keep a project board up to date the whole way.

**ERP Integrator** turns that into one agentic workflow. The partner's contract goes in. Out comes reviewed, tested integration code in a pull request, tracked on a project board. An engineer approves before anything ships, and gets pulled in automatically when something doesn't match expectations.

It's a real problem: Jacob builds these by hand today in NetSuite. Typical work is RESTlets the 3PL calls to fetch orders, write back their order ID, and post fulfillments with tracking numbers.

## 2. Users

| User | What they do with it |
|---|---|
| **Integration engineer** (primary) | Owns the code. Approves the handoff; gets escalations when tests or the ERP don't match the contract. |
| **Ops / partner-onboarding manager** | Watches progress on the GitHub Project board; gets status updates. |
| **3PL partner** | Sends the API contract; receives "ready for testing" instructions. |

## 3. Fictional cast (no real company data anywhere)

- **CRONUS USA, Inc.**: us. It's Business Central's standard demo company, with about 20 sales orders, customers and items. The BC screens in the demo show CRONUS, so the story does too. **Don't rename the BC company.**
- **Fabrikam Logistics**: the new 3PL partner in the demo. Their contract is [`data/partners/fabrikam-logistics/fabrikam-logistics.openapi.yaml`](../data/partners/fabrikam-logistics/fabrikam-logistics.openapi.yaml) (written Dec 7), and the message that starts a run is [`onboarding-request.md`](../data/partners/fabrikam-logistics/onboarding-request.md). The expected findings (mappings, the gap, the open question, the traps) are in [`data/README.md`](../data/README.md).
- **4–6 more fictional 3PLs** for the eval set (e.g. Contoso Freight, Tailspin Fulfillment). Each has different auth, naming, pagination and payload styles, plus planted defects.

## 4. The integration being built (demo scenario)

**Inbound pattern, the RESTlet equivalent:** Fabrikam calls CRONUS's integration API.

| # | Partner call | What our code does in Business Central |
|---|---|---|
| 1 | `GET /orders?status=ready` | List released sales orders not yet acknowledged |
| 2 | `POST /orders/{orderNo}/acknowledgement` `{fabrikamOrderId}` | Write the partner's order ID to `salesOrder.externalDocumentNumber` (**External Document No.** on the order header; confirmed in BC) |
| 3 | `POST /orders/{orderNo}/shipments` `{carrier, trackingNumber, shippedAt, lines[]}` | Ship the order (`shipAndInvoice` bound action) and record tracking |

Auth: the partner sends an API key header. The generated code is a small **Python FastAPI service** (the "integration adapter") in the `cronus-integrations` repo. It calls the Business Central API v2.0 as a scoped service principal. A Business Central-native custom API written in AL (the true RESTlet twin) is a stretch goal.

**Tracking: a confirmed API gap (checked Dec 5 over Business Central MCP).** The tables have it; API v2.0 doesn't.
- `Sales Header` (table 36) and `Sales Shipment Header` (table 110) both have `Package Tracking No.` and `Shipping Agent Code`.
- The v2.0 `salesOrders` (page 30028) and `salesShipments` (page 30062) APIs expose neither. `salesShipments` is read-only (GET).
- **Trap:** the AI-written description of `salesShipments` says it includes "tracking details", but its 42-field list has no tracking field. `erp_analyst` must ground on the field list (`_availableFields` from `bc_actions_describe`), never on an API's prose description. That's an eval case.

So endpoint 3 has no standard field to write tracking to. It's a real gap of exactly the kind the hard rule exists for. **Decided Dec 7:** it's the demo's real escalation. `integration_planner` flags it, and the engineer decides between dropping tracking for v1 and the AL custom API (stretch).

**More findings from the live data (Dec 7).** They go into [`bc-api-playbook.md`](../data/kb/bc-api-playbook.md), so the agents get them through RAG:
- **Status names are a trap.** API v2.0 `status` is `Draft` / `In Review` / `Open`. The API's `Open` means **Released** in the UI, and the UI's "Open" is the API's `Draft` (verified). Jacob released S-ORD101001, 101005, 101010 and 101013 on Dec 7. The ready filter returns 3 of them, because **S-ORD101005 already has `Y-3` in `externalDocumentNumber`**. That's a built-in test of the never-overwrite rule.
- **`externalDocumentNumber` already holds values on some older orders** (`Y-3`, `W-1`, `SVC-1`; they look like customer PO numbers). Convention: only write the 3PL's order ID when the field is empty, never overwrite it, and return 409 otherwise. That's a good ERP-expert review check and a planted-defect eval.
- **Field names differ between endpoints.** `salesShipments` has `shipmentMethodCode`, but `salesOrders` only has `shipmentMethodId` (a GUID). Claude asked `salesOrders` for `shipmentMethodCode` while exploring, and Business Central rejected it with 400 "Could not find a property named 'shipmentMethodCode'". That's the hard rule in action, and a good anecdote for the video.
- **Blank dates come back as `0001-01-01`.** Map them to null.
- **CRONUS shipment methods are Incoterms codes** (FOB, EXW, CIF, …, plus DELIVERY and PICKUP), not carrier service levels. A partner's service level has no ERP source, which makes it a good contract open question.
- **Bound actions such as `shipAndInvoice` can't be discovered through the agent's MCP configuration**, because allowing actions would also allow posting. The playbook is the source of truth for actions.

**Escalation in the demo doesn't depend on the tracking gap.** `test_monitor` escalates whenever CI or the contract deviates from the plan. If a real schema gap turns up (tracking or anything else), the rule still holds: `integration_planner` **must not invent ERP fields**. It flags the gap and escalates. That rule is also an eval: **schema adherence**.

## 5. Architecture

One Microsoft Agent Framework workflow, hosted as one Foundry hosted agent (Responses protocol). This is the same shape as the stub graph, with the nodes renamed and made real.

**As built:** [architecture.md](architecture.md) has the diagram drawn from the code, with the `engineer_escalation` gate, the toolbox and what is still a stub. Use that one for the write-up; this section is the original target.

```mermaid
flowchart LR
    U([Partner request +<br/>API contract]) --> I[intake]
    I --> CA[contract_analyst]
    I --> EA[erp_analyst]
    CA --> P[integration_planner]
    EA --> P
    P --> B1[builder 1]
    P --> B2[builder 2]
    P --> B3[builder 3]
    B1 --> RP{{review_panel<br/>GroupChatBuilder}}
    B2 --> RP
    B3 --> RP
    RP --> PUB[publisher]
    PUB --> TM[test_monitor]
    TM -- tests deviate --> ESC[/engineer escalation<br/>HITL/]
    TM -- green --> HA[/human_approval<br/>HITL/]
    ESC --> HA
    HA --> REL[release]
    REL --> N([PR merged · board updated<br/>partner + engineer notified])
```

| Node | Job | Output (Pydantic) | Tools (least privilege) | Grounding |
|---|---|---|---|---|
| `intake` | Free text ("Fabrikam Logistics is our new 3PL, contract attached") → structured request. Creates the tracker card. | `OnboardingRequest` | GitHub MCP: create project item | none |
| `contract_analyst` | Parse the partner's OpenAPI contract: operations, auth, schemas, examples, ambiguities. | `ContractSpec` | `fetch_contract` (allowlisted URLs only) | the contract |
| `erp_analyst` | Discover the Business Central entities/fields/actions the contract touches; find gaps. | `ErpContext` | Business Central MCP (**read-only** configuration), or the `bc_metadata` function tool | live ERP schema |
| `integration_planner` | Field mappings partner ↔ Business Central, endpoint work packages, gaps + options, open questions. | `BuildPlan` | Azure AI Search | integration standards, Business Central playbook (cited) |
| `builder` ×N | One per endpoint package: FastAPI route, Business Central client calls, pytest tests. | `CodeArtifact` | Azure AI Search | coding + testing standards (cited) |
| `review_panel` | **`GroupChatBuilder`** nested as one node via `WorkflowExecutor`: **author** (applies fixes) + **security**, **standards**, **ERP-expert** reviewers. A `selection_func` picks speakers deterministically. `termination_condition` = unanimous APPROVED; `max_rounds` = 3, then REJECTED. | `PanelVerdict` | Azure AI Search | security checklist, standards |
| `publisher` | Branch, commit files, open **draft PR**, link the PR to the card, set status *In Review*. | `PullRequestRef` | GitHub MCP: repo/PR/project write | none |
| `test_monitor` | Wait for PR checks (pytest + contract conformance + secret scan); summarize. On deviation → escalate. | `TestReport` | GitHub MCP: actions read | none |
| `human_approval` | Engineer approves merge (or takes over). Workflow pauses; resumes next turn. | approval | none (HITL) | none |
| `release` | Merge PR, set *Partner Testing*, notify partner + engineer. | `ReleaseNote` | GitHub MCP write; Outlook send if we get a mailbox (§7) | onboarding runbook (message templates) |

**Least privilege by construction:** each node only gets the tools in its row.
- Builders can't push code.
- Only `publisher` and `release` can write to GitHub.
- Nothing can write to the ERP: the agent's Business Central MCP configuration is read-only. The generated integration, not the agent, writes to Business Central at runtime.

## 6. Why multi-agent beats one agent (required by the guidelines)

- **Different tools, different permissions.** A single agent would need ERP, GitHub-write, email and search access all at once. Splitting it gives per-node least privilege and a smaller blast radius.
- **Different grounding.** The contract, the live ERP schema, and the company standards are separate sources of truth. Each specialist reasons over one and cites it.
- **Parallelism.** Contract and ERP analysis run concurrently. Endpoint builders fan out per package.
- **Adversarial review.** Separate reviewers catch defects the author misses. We *measure* it with planted-defect evals (§11).
- **Independent evaluation and swapability.** Each node has its own eval. A different ERP (say NetSuite, or Odoo) means swapping `erp_analyst`'s tools and the ERP playbook, not rewriting everything.

## 7. Platform and connections

**One tenant.** Foundry, the agent's identity, Business Central and the Entra apps all live in the Entra tenant behind Jacob's personal "Personal Lab" subscription. Get the tenant ID from `az account show --query tenantId`; don't commit it. The Goodall Automation tenant is not used.

**Two identities in that tenant:**
- **Jacob's gmail login** is an external guest user. It has Azure RBAC (Owner on Personal Lab) and does all Azure and Foundry work. It has **no Business Central license**.
- **The work account** (`jacob@<tenant>.onmicrosoft.com`) is a member user and Global Administrator, with MFA on. It's the Business Central trial user and has **no Azure RBAC**.

| System | Used for | How it's connected | Auth | Risk |
|---|---|---|---|---|
| Foundry hosted agent | Hosts the workflow | `azd deploy` (already working) | Agent identity | Low. Proven. |
| `gpt-6.2-sol` | All LLM nodes | `pipeline/clients.py` (Chat Completions workaround) | Agent identity + Foundry User role | Low |
| **Foundry toolbox** | One MCP endpoint bundling Search, GitHub (and Outlook if we get a mailbox) | `FoundryToolbox` from `agent_framework_foundry_hosting` (installed) | Agent → toolbox: Entra, scope `https://ai.azure.com/.default`; toolbox → services: project connections | Medium (new to this repo; Jacob has done it before) |
| Azure AI Search + Blob | Knowledge base (RAG) | Blob container as the knowledge source (Jacob's proven setup); docs uploaded from `data/kb/`. Connected through the toolbox; citations come back in `structuredContent.documents[]` | Project connection | Low. **Not provisioned yet.** |
| **GitHub** (repo, Project, Actions) | Code, PRs, CI, **work tracker** | GitHub remote MCP in the toolbox via a **custom-keys connection**: `Authorization: Bearer <PAT>` + `X-MCP-Toolsets: default,projects,actions` | **Fine-grained PAT** scoped to the one repo + the Project. That needs a **free org** (e.g. `cronus-usa-demo`): as far as we know, fine-grained PATs can't reach Projects owned by a personal account. Verify in Phase 0b. | Medium. Projects toolset is opt-in; verify `tools/list`. |
| **Business Central MCP** | `erp_analyst` schema discovery (and, stretch, verifying partner test calls landed) | See auth options below | Delegated user token (Entra app, `Financials.ReadWrite.All`, admin consent) | **Medium.** Proven locally (option 2, Dec 5); hosted auth still open. |
| Business Central API v2.0 | The *generated adapter's* runtime calls | Plain REST from the adapter | Service-to-service Entra app, registered on BC's **Microsoft Entra Applications** page with a scoped permission set | Low |
| Outlook (optional) | Notifications (partner + engineer) | Toolbox gateway connector, `SendEmailV2` | OAuth consent once. **Needs a mailbox:** the work account has no M365 license. Either assign M365 Business Basic (small monthly cost) or use cut line #1. **Decide before Phase 3.** | Low once licensed |

**Business Central routing headers:** `TenantId=<tenant id>`, `EnvironmentName=Production`, `Company=CRONUS USA, Inc.`, `ConfigurationName=erp-analyst-readonly`. All of these are in the gitignored root `.env`. There's no sandbox environment: the trial's `Production` holds throwaway demo data, so treat it as dev. If test postings mess it up, copy it to a sandbox later.

**Read-only MCP configuration `erp-analyst-readonly` (live, Dec 5).** It's on BC page 8350, "Model Context Protocol (MCP) Server Configurations".

Settings:
- **Server features:** Dynamic Tool Mode on, Discover Read-Only Objects off, Data Query Tools (Preview) on, Unblock Edit Tools off.
- **Available APIs, all v2.0, Allow Read only:** Items (page 30008), Customers (30009), Shipment Methods (30024), Sales Orders (30028), Sales Order Lines (30044), Sales Shipments (30062).

Verified:
- The server exposes exactly 7 `List_*` actions, all on those pages.
- Searches outside them (vendors, purchasing, G/L) return nothing.
- No action writes.

Least-privilege notes for the write-up:
- **The built-in default configuration exposes every read-only API in the company.** So `erp-analyst-readonly` is now **the default** (Dec 7, verified): a client that omits `ConfigurationName` gets the same 7 read-only tools, not broad access.
- **The Data Query tools are broader than the API allowlist.** `bc_data_query` can return rows from any table the user can read. So the client allowlists tools too: `erp_analyst` gets `bc_actions_search`, `bc_actions_describe`, `bc_data_find_tables` and `bc_data_get_table_schema`, and never `bc_actions_invoke` or `bc_data_query`. That's defence in depth: a server-side configuration plus a client-side tool allowlist.

**Business Central MCP auth (spike done Dec 5).** The Business Central MCP server (`https://mcp.businesscentral.dynamics.com`, streamable HTTP only) supports **delegated user auth only**: a registered Entra app, no dynamic client registration, admin consent.

2. ✅ **Proven locally Dec 5: direct from our code.**
   - **App:** a public-client Entra app with delegated `Financials.ReadWrite.All` on "Dynamics 365 Business Central", with admin consent. Its client ID is in `.env` as `BC_MCP_CLIENT_ID`.
   - **Token:** scope `https://mcp.businesscentral.dynamics.com/Financials.ReadWrite.All`, taken from the server's protected-resource metadata. The work account signs in once with device code. Tokens stay in the OS-encrypted MSAL cache.
   - **Request:** the token plus the routing headers above.
   - **Spike:** [`spikes/bc_mcp_probe.py`](../spikes/bc_mcp_probe.py).
   - **In the agent:** Agent Framework's `MCPStreamableHTTPTool(url, header_provider=..., http_client=...)` does the same.
   - **Hosted, still open:** the container has no user to sign in. The demo-grade answer is a refresh token for the work account in Key Vault. The production story is on-behalf-of the signed-in engineer.
   - **Retries:** from the dev machine, about 1 in 4 connections fails with `ConnectError`/`ConnectTimeout`, sometimes mid-session, and a retry succeeds. The real tool retries each call with backoff and reconnects if needed.
1. **Foundry MCP connection with OAuth (user sign-in), in a toolbox.** This is how Jacob ran NetSuite MCP on a hosted agent: Foundry shows a sign-in link on first use and stores the token itself. **Chosen direction (Dec 7); not built yet.** Findings the same day:
   - **The hosting layer supports it, workflows included.** `agent-framework-foundry-hosting` turns the gateway's consent error (`-32006`) into an `oauth_consent_request` item in the playground. A workflow node can pause on it with `ctx.request_info(...)`, just like an approval.
   - **The routing headers aren't needed.** With only the user's token, Business Central's tools take `environmentName` and `company` as **tool arguments** (and `list_environments`/`list_companies` exist). Verified locally: `bc_actions_describe` works with token + arguments, no headers. `ConfigurationName` isn't needed either, because `erp-analyst-readonly` is the default. Our code injects the two arguments, so the model never guesses them.
   - **Likely:** the sign-in link is a separate Entra sign-in, so Jacob can stay in Foundry as the gmail login and sign in to Business Central as the work account in that dialog. Verify in the playground.
   - **Connection values** ("Add Model Context Protocol tool", OAuth Identity Passthrough). Source: the server's own metadata, `https://mcp.businesscentral.dynamics.com/.well-known/oauth-protected-resource`, which names Entra as the authorization server and the scope below.
     - Name `BusinessCentralMCP`; endpoint `https://mcp.businesscentral.dynamics.com`.
     - **Client ID:** the existing app "ERP Integrator - BC MCP (dev)", which already has delegated `Financials.ReadWrite.All` with admin consent. **Client secret:** a new secret on that app (paste its Value only into Foundry).
     - Auth URL `https://login.microsoftonline.com/<tenant>/oauth2/v2.0/authorize`; Token URL and Refresh URL `.../oauth2/v2.0/token`.
     - **Scopes:** `https://mcp.businesscentral.dynamics.com/Financials.ReadWrite.All offline_access`, separated by a space. Not `MCP`: that's NetSuite's scope name, because NetSuite is its own OAuth server; for Business Central the OAuth server is Entra.
     - After **Connect**, add Foundry's redirect URL to the app under Authentication → Web.
     - **If the sign-in fails with AADSTS700025** ("client is public"), it's because the app allows public-client flows for the laptop sign-in. Fix: a separate confidential app.
   - **Open risk:** a Microsoft Q&A moderator (May 2026) said hosted agents can't show `oauth_consent_request`. Our hosting build (1.0.0b261112, Nov 2026) has toolbox consent code for exactly that, so it's probably supported now, but unproven. Users also need the **Foundry Agent Consumer** role on the project. If it fails, fall back to the Key Vault refresh token.
0. **`bc_metadata` function tool** (reads the API v2.0 `$metadata` read-only with the service-to-service app). No longer needed up front; it's the fallback if neither hosted option works.
3. **Fallback:** the `bc_metadata` tool plus read-only REST function tools. We'd lose "ERP over MCP", but MCP is still used for GitHub and Search. **Odoo 20** (built-in `/mcp`, static API key) is the ERP fallback only if Business Central itself falls over.

## 8. What the agent produces

```
cronus-integrations/                         (GitHub repo in the demo org; the agent's output)
├─ partners/fabrikam-logistics/
│  ├─ contract/fabrikam-logistics.openapi.yaml
│  ├─ app/            main.py (FastAPI routes) · bc_client.py · models.py · auth.py
│  ├─ tests/          test_endpoints.py (pytest; Business Central client faked)
│  ├─ integration.yaml  field mappings, gaps, decisions, owner
│  └─ README.md       runbook: endpoints, auth, how the partner tests
└─ .github/workflows/partner-ci.yml
     pytest · contract conformance (Schemathesis against the partner's OpenAPI) · gitleaks secret scan
```

**The agent never executes generated code.** CI does, and `test_monitor` reads the results.

The GitHub Project **"Partner Integrations"** has a Status field: *Intake → Analysis → Building → In Review → Awaiting Approval → Partner Testing → Live*, plus *Needs Engineer*. Every node moves the card, so the board is the live audit trail.

## 9. Knowledge base (RAG)

Short fictional CRONUS USA docs (written Dec 7: 5 docs, 41 sections). The master copies live in [`data/kb/`](../data/kb/), so changes show up in git like code changes. They're uploaded to a Blob container, which is the knowledge source for Azure AI Search. The planner, builders and reviewers must cite them as `doc#section`, using the doc's file name and the `##` heading in the retrieved chunk.

| Doc | Covers |
|---|---|
| `integration-standards.md` | Project layout, naming, idempotency keys, retries/backoff, structured logging, error contract, versioning |
| `security-checklist.md` | Auth patterns, secrets in Key Vault only, input validation, PII handling |
| `bc-api-playbook.md` | Which Business Central entities we use, the `externalDocumentNumber` convention, shipping, where tracking goes, **known API gaps** |
| `testing-standards.md` | Required tests, contract conformance, fixtures, coverage bar |
| `partner-onboarding-runbook.md` | Board statuses, message templates, SLAs, escalation rules |

## 10. Workflow mechanics

- **Framework:** agent-framework-core **1.26.0** + agent-framework-orchestrations **1.4.2**. We upgraded from 1.17 on 2026-12-04: nothing pinned us to 1.17 (the hosting package needs core `>=1.15,<2`). The stub pipeline passed approve, reject, streaming and checkpoint-resume on 1.26 with no deprecation warnings.
- **Hosting and model route (Dec 7):**
  - We're on agent-framework-foundry-hosting 1.0.0b261112, which brings mcp 2.3; core 1.26's `MCPStreamableHTTPTool` needs it.
  - All LLM nodes use the Responses API on the Foundry *account* route. gpt-6.2-sol can't call tools over Chat Completions, and the project Responses route is still broken (CLAUDE.md "Known issues").
- **First real run (Dec 7):** intake → contract + ERP analysis → approval pause → resume, in about 65 s.
  - `erp_analyst` made 17–28 live MCP calls and verified every field in code.
  - It found the real gap (carrier and tracking) and, without the knowledge base, both data traps: Released vs `Open`, and `externalDocumentNumber` already used.
  - Before its instructions said writes aren't gaps, it reported 7 "gaps", because it can only see read actions by design.
- **Fan-out/fan-in:** contract + ERP analysis in parallel; builders sharded across a fixed pool, as with the mockup workers.
- **Group chat:** `GroupChatBuilder` with `selection_func` (deterministic speaker order), `termination_condition` (unanimous APPROVED), and `max_rounds=3`, nested in the main graph via `WorkflowExecutor`. This replaces the stub's custom round-robin.
- **HITL:** `request_info` + `function_approval_request`, checkpointed across turns. Works with a typed "approve" or an MCP approval item. There are two HITL points: engineer escalation (conditional) and merge approval.
- **Bounded loops only:** review rounds ≤ 3; CI auto-fix attempts ≤ 1 (stretch).

## 11. Production readiness (guidelines step 2)

**Observability**
- **Traces:** connect App Insights (`aif-...-appinsights`) to the Foundry project. Agent Framework emits OpenTelemetry spans per workflow, executor, agent call and tool call. Verify they show up in the portal's Traces tab.
- **Metrics per integration:** latency and tokens per node, review rounds, escalation rate, approval wait time, first-try CI pass rate, cost per integration.
- **How it's used:** find the slow or failing node; spot contract styles that keep escalating; compare prompt changes against the eval baseline.

**Evaluation**
- **Dataset:** 5–8 fictional partner contracts with ground truth (expected operations, expected field mappings, planted defects such as a missing idempotency key, a hard-coded secret, a wrong field mapping, or an invented ERP field).
- **Metrics:** contract coverage (every operation implemented and tested), **schema adherence** (no invented Business Central fields), **defect catch rate** (review panel), first-try CI pass rate, plus Foundry evaluators for **groundedness** (citations vs retrieved standards), **task adherence**, and **tool-call accuracy**.
- **Lifecycle:** run evals on every PR to *this* repo (GitHub Action + `azd ai eval`) and gate merges on thresholds. Production traces that escalated become new eval cases.

**Governance and reliability**
- Least-privilege tools per node, and a fine-grained PAT (one repo + one Project).
- Read-only Business Central MCP configuration for the agent; the integration runs as a scoped service principal.
- HITL before merge; automatic escalation on deviation.
- Structured outputs between nodes; bounded loops.
- Secret scanning in CI; content-safety guardrail on the model deployment.
- Audit trail: PR, board history and traces.
- Fictional data only.

## 12. Build plan

Jacob has the weekend, so the budget is more than 10 hours. Extra time goes to **evals and the write-up, not more features**. The cut lines stay.

| Phase | Hours | Work | Exit criteria |
|---|---|---|---|
| ✅ **Setup** | done | BC trial in the Foundry tenant (Dec 3) · agent-framework 1.26 + orchestrations (Dec 4) | |
| **0a. Unblock analysis** | 2.5 | ✅ BC MCP server + read-only configuration (J) · ✅ delegated Entra app for MCP (J+C) · ✅ **BC MCP auth spike**: option 2 proven locally (Dec 5) · Service-to-service Entra app for the adapter's REST calls (J+C) · ✅ Fabrikam contract + 5 KB docs (Dec 7; J reviews) · AI Search service + index + toolbox Search connection (C writes, J runs) · Hosted BC MCP auth (option 1 or hosted option 2, §7) | ✅ `erp_analyst` can read the BC schema over MCP (locally); toolbox `tools/list` shows search |
| **1. Analysis agents** | 2.0 | ✅ `intake`, `contract_analyst`, `erp_analyst`, `integration_planner` real (Dec 7). Planner grounded in the Foundry IQ KB; code verifies every field and citation | Fabrikam contract → correct `BuildPlan` with citations; nothing invented |
| **2. Build + review** | 2.0 | `builder` ×N; `review_panel` on `GroupChatBuilder` (author + 3 reviewers) | Code + tests generated; the panel catches a planted defect |
| **0b. Ship-loop setup** | 1.0 | Free GitHub org + `cronus-integrations` repo + Project + fine-grained PAT + toolbox custom-keys connection (toolsets header) · Outlook decision | Toolbox `tools/list` shows GitHub incl. projects |
| **3. Ship loop** | 2.5 | `publisher`, CI workflow, `test_monitor`, escalation + approval HITL, `release` (+ email if licensed) | End to end in the playground: request → draft PR → green CI → approve → merged, board updated. **Record the demo right away.** |
| **4. Evals + observability** | 1.5 | Eval dataset + run, traces verified, one App Insights view | Eval scores table + trace screenshots for the doc |
| **5. Submission** | 2–3 | Document (PDF/Word) + recorded presentation | Guidelines checklist in `CLAUDE.md` all ticked |

**Cut lines if we fall behind (cut in this order):**
1. Email → board + PR comments only.
2. Live Business Central MCP when hosted → the `bc_metadata` tool (about 20 minutes to build).
3. `test_monitor` polling → a manual "check status" turn.
4. Builders sharded → a single builder.

**Stretch (only if ahead, and after evals):**
- Deploy the adapter on merge (Container Apps/Functions), have a partner simulator make test calls, and verify the records in Business Central via MCP.
- Email intake (Outlook `GetEmailsV2`).
- An AL custom API exposing the tracking field, via AL-Go for GitHub.
- A GitHub Action callback that resumes the workflow instead of polling.
- A CI auto-fix loop.

## 13. Risks

| Risk | Likelihood | Mitigation |
|---|---|---|
| Business Central MCP auth when hosted (delegated-only; the caller must be a licensed BC user) | Medium | Works locally (option 2, Dec 5). Hosted: option 1 or a Key Vault refresh token (§7); `bc_metadata` tool as the fallback |
| Business Central MCP connections fail intermittently (about 1 in 4 from the dev machine) | Medium | Retry with backoff in the tool |
| GitHub Projects toolset not reachable via the toolbox, or fine-grained PAT can't reach the Project | Medium | Free org; custom-keys connection with an explicit toolsets header; fallback is GitHub Issues + labels as the tracker |
| Waiting on CI inside one hosted turn | Medium | Bounded poll (~3 min); else a "check status" turn |
| gpt-6.2-sol Responses route bug blocks a hosted tool | Low | Toolbox tools are MCP and work over Chat Completions; re-test the route weekly |
| Codegen quality/variance | Medium | Narrow templates in standards docs; review panel; CI gate; evals |
| BC trial deleted after 45 days unused | Low | Sign in weekly; it lasts as long as we stay in CRONUS |
| A live demo fails on presentation day | Medium | Record the demo as soon as the happy path runs |
| Scope creep | High | Cut lines above; one node real at a time (CLAUDE.md convention) |

## 14. Decisions

**Resolved**
- ERP: Business Central, in the same tenant as Foundry. Odoo is the fallback only. (Dec 3)
- No tenant move; Goodall Automation is not used. (Dec 3)
- No sandbox; `Production` holds demo data and counts as dev. (Dec 3)
- "Us" = CRONUS USA, Inc. (Dec 3)
- Upgrade to agent-framework 1.26 and use `GroupChatBuilder`. (Dec 4)
- Business Central MCP from our own code (option 2), with the read-only configuration `erp-analyst-readonly`. (Dec 5)
- The tracking gap is the demo's real escalation: `integration_planner` flags it, and the engineer decides. (Dec 7)
- `erp-analyst-readonly` becomes the BC MCP default configuration (least privilege). (Dec 7)
- Solo repo: work on `main`, no feature branches. (Dec 7)
- Knowledge base: Blob storage as the knowledge source for Azure AI Search, the setup Jacob has used with a Foundry hosted agent before. The master copies of the docs stay in `data/kb/` and get uploaded to Blob, so changes are reviewed in git. (Dec 7)
- Planner gaps: a `BuildPlan` with blocking gaps goes to the engineer-escalation HITL (`engineer_escalation`) *before* the builders run. The engineer approves the recommendation, writes their own decision (recorded on the gap), or stops the run. Test deviations will be the second trigger in Phase 3. (Dec 7)
- The KB is wired directly (MCP endpoint, Entra) for now; per-tier Foundry toolboxes start with GitHub in Phase 0b. (Dec 7)

**Open (Jacob)**
1. **GitHub:** a free org for the demo (e.g. `cronus-usa-demo`) with a fine-grained PAT? The PM and Claude both lean yes. Decide by Phase 0b.
2. **Inbound (RESTlet-style) as the demo pattern:** assumed yes; everything above builds on it.
3. **Email:** M365 Business Basic on the work account, or cut line #1? Decide before Phase 3.
4. ~~Where planner gaps go~~: decided Dec 7, see above.
5. **Hosted BC MCP auth:** option 1 (toolbox passthrough; the demo runs as the work account) or option 2 hosted (Key Vault refresh token)? Test option 1 first.

## Sources

- Business Central MCP: [overview](https://learn.microsoft.com/en-us/dynamics365/business-central/dev-itpro/ai/mcp-overview) · [configure](https://learn.microsoft.com/en-us/dynamics365/business-central/dev-itpro/ai/configure-mcp-server) · [non-Microsoft clients](https://learn.microsoft.com/en-us/dynamics365/business-central/dev-itpro/ai/use-mcp-server-non-microsoft)
- Business Central API v2.0: [salesOrder resource](https://learn.microsoft.com/en-us/dynamics365/business-central/dev-itpro/api-reference/v2.0/resources/dynamics_salesorder) · [track packages (UI)](https://learn.microsoft.com/en-ca/dynamics365/business-central/sales-how-track-packages)
- Business Central trial: [sign up](https://learn.microsoft.com/en-ca/dynamics365/business-central/trial-signup) · [trial FAQ](https://learn.microsoft.com/pl-pl/dynamics365/business-central/trial-faq)
- GitHub MCP: [configure toolsets](https://docs.github.com/en/copilot/how-tos/provide-context/use-mcp-in-your-ide/configure-toolsets) · [Projects support](https://github.blog/changelog/2025-10-14-github-mcp-server-now-supports-github-projects-and-more/) · [Projects tools update (Jan 2026)](https://github.blog/changelog/2026-01-28-github-mcp-server-new-projects-tools-oauth-scope-filtering-and-new-features/) · [server configuration](https://raw.githubusercontent.com/github/github-mcp-server/main/docs/server-configuration.md)
- Foundry toolbox: [toolbox docs](https://learn.microsoft.com/azure/foundry/agents/how-to/tools/toolbox) · [MAF toolbox sample](https://github.com/microsoft-foundry/foundry-samples/tree/main/samples/python/hosted-agents/agent-framework/responses/04-foundry-toolbox) · local skill: `.agents/skills/microsoft-foundry/foundry-agent/create/references/use-toolbox-in-hosted-agent.md`, `foundry-tool-catalog.md`
