# ERP Integrator: plan v1

> **Status:** draft for Jacob's review, 2026-12-03. Once approved, this replaces the "New Product Onboarding" scenario in `CLAUDE.md`. The stubbed graph already in `pipeline/` (sequential, fan-out/fan-in, group chat, HITL; proven locally and hosted) is the skeleton this plan builds on.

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
| **Ops / partner-onboarding manager** | Watches progress on the GitHub Project board; gets status emails. |
| **3PL partner** | Sends the API contract; receives "ready for testing" instructions. |

## 3. Fictional cast (no real company data anywhere)

- **Northwind Traders**: us. Runs **Dynamics 365 Business Central** (a sandbox with CRONUS demo data, renamed "Northwind Traders").
- **Fabrikam Logistics**: the new 3PL partner in the demo. Their contract is `fabrikam-logistics.openapi.yaml`, which we write.
- **4–6 more fictional 3PLs** for the eval set (e.g. Contoso Freight, Tailspin Fulfillment). Each has different auth, naming, pagination and payload styles, plus planted defects.

## 4. The integration being built (demo scenario)

**Inbound pattern, the RESTlet equivalent:** Fabrikam calls Northwind's integration API.

| # | Partner call | What our code does in Business Central |
|---|---|---|
| 1 | `GET /orders?status=ready` | List released sales orders not yet acknowledged |
| 2 | `POST /orders/{orderNo}/acknowledgement` `{fabrikamOrderId}` | Write the partner's order ID to `salesOrder.externalDocumentNumber` |
| 3 | `POST /orders/{orderNo}/shipments` `{carrier, trackingNumber, shippedAt, lines[]}` | Ship the order (`shipAndInvoice` bound action) and record tracking |

Auth: the partner sends an API key header. The generated code is a small **Python FastAPI service** (the "integration adapter") in the `northwind-integrations` repo. It calls the Business Central API v2.0 as a scoped service principal. A Business Central-native custom API written in AL (the true RESTlet twin) is a stretch goal.

**The designed "gap" moment.** The standard Business Central v2.0 `salesOrder` API has `externalDocumentNumber` and `shipAndInvoice`, but **no package-tracking field**. (We confirm this in the Phase 0 spike.)
- `erp_analyst` discovers the gap from the live ERP schema.
- `integration_planner` must not invent the field. It flags the gap and escalates: build a custom AL API (engineer), or use an interim workaround.

That's an honest, realistic escalation, and it's also an eval: **schema adherence**, meaning no invented ERP fields.

## 5. Architecture

One Microsoft Agent Framework workflow, hosted as one Foundry hosted agent (Responses protocol). This is the same shape as the stub graph, with the nodes renamed and made real.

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
    B1 --> RP{{review_panel<br/>group chat}}
    B2 --> RP
    B3 --> RP
    RP --> PUB[publisher]
    PUB --> TM[test_monitor]
    TM -- tests deviate --> ESC[/engineer escalation<br/>HITL/]
    TM -- green --> HA[/human_approval<br/>HITL/]
    ESC --> HA
    HA --> REL[release]
    REL --> N([PR merged · board updated<br/>partner + engineer emailed])
```

| Node | Job | Output (Pydantic) | Tools (least privilege) | Grounding |
|---|---|---|---|---|
| `intake` | Free text ("Fabrikam Logistics is our new 3PL, contract attached") → structured request. Creates the tracker card. | `OnboardingRequest` | GitHub MCP: create project item | none |
| `contract_analyst` | Parse the partner's OpenAPI contract: operations, auth, schemas, examples, ambiguities. | `ContractSpec` | `fetch_contract` (allowlisted URLs only) | the contract |
| `erp_analyst` | Discover the Business Central entities/fields/actions the contract touches; find gaps. | `ErpContext` | Business Central MCP (**read-only** configuration) | live ERP schema |
| `integration_planner` | Field mappings partner ↔ Business Central, endpoint work packages, gaps + options, open questions. | `BuildPlan` | Azure AI Search | integration standards, Business Central playbook (cited) |
| `builder` ×N | One per endpoint package: FastAPI route, Business Central client calls, pytest tests. | `CodeArtifact` | Azure AI Search | coding + testing standards (cited) |
| `review_panel` | Group chat: **author** (applies fixes) + **security**, **standards**, **ERP-expert** reviewers. Max 3 rounds; unanimous APPROVED or REJECTED. | `PanelVerdict` | Azure AI Search | security checklist, standards |
| `publisher` | Branch, commit files, open **draft PR**, link the PR to the card, set status *In Review*. | `PullRequestRef` | GitHub MCP: repo/PR/project write | none |
| `test_monitor` | Wait for PR checks (pytest + contract conformance + secret scan); summarize. On deviation → escalate. | `TestReport` | GitHub MCP: actions read | none |
| `human_approval` | Engineer approves merge (or takes over). Workflow pauses; resumes next turn. | approval | none (HITL) | none |
| `release` | Merge PR, set *Partner Testing*, email partner + engineer. | `ReleaseNote` | GitHub MCP write, Outlook send | onboarding runbook (email templates) |

**Least privilege by construction:** each node only gets the tools in its row.
- Builders can't push code.
- Only `publisher` and `release` can write to GitHub.
- Nothing can write to the ERP: the agent's Business Central MCP configuration is read-only. The generated integration, not the agent, writes to Business Central at runtime.

## 6. Why multi-agent beats one agent (required by the guidelines)

- **Different tools, different permissions.** A single agent would need ERP, GitHub-write, email and search access all at once. Splitting it gives per-node least privilege and a smaller blast radius.
- **Different grounding.** The contract, the live ERP schema, and the company standards are separate sources of truth. Each specialist reasons over one and cites it.
- **Parallelism.** Contract and ERP analysis run concurrently. Endpoint builders fan out per package.
- **Adversarial review.** Separate reviewers catch defects the author misses. We *measure* it with planted-defect evals (§11).
- **Independent evaluation and swapability.** Each node has its own eval. A different ERP (say NetSuite) means swapping `erp_analyst` and the ERP playbook, not rewriting everything.

## 7. Platform and connections

| System | Used for | How it's connected | Auth | Risk |
|---|---|---|---|---|
| Foundry hosted agent | Hosts the workflow | `azd deploy` (already working) | Agent identity | Low. Proven today. |
| `gpt-6.2-sol` | All LLM nodes | `pipeline/clients.py` (Chat Completions workaround) | Agent identity + Foundry User role | Low |
| **Foundry toolbox** | One MCP endpoint bundling Search, GitHub, Outlook | `FoundryToolbox` from `agent_framework_foundry_hosting` (installed) | Agent → toolbox: Entra, scope `https://ai.azure.com/.default`; toolbox → services: project connections | Medium (new to this repo; Jacob has done it before) |
| Azure AI Search + Blob | Knowledge base (RAG) | `azure_ai_search` tool in the toolbox; citations come back in `structuredContent.documents[]` | Project connection | Low |
| **GitHub** (repo, Project, Actions) | Code, PRs, CI, **work tracker** | GitHub remote MCP in the toolbox via a **custom-keys connection**: `Authorization: Bearer <PAT>` + `X-MCP-Toolsets: default,projects,actions` | PAT (classic with `repo`,`project`, or fine-grained on a free org) | Medium. Projects toolset is opt-in; verify `tools/list` in Phase 0. |
| **Business Central MCP** | `erp_analyst` schema discovery (and, stretch, verifying partner test calls landed) | See auth options below | Delegated user token (Entra app, `Financials.ReadWrite.All`) | **High.** Spike first. |
| Business Central API v2.0 | The *generated adapter's* runtime calls | Plain REST from the adapter | Service-to-service Entra app, registered in Business Central with a scoped permission set | Low |
| Outlook | Notifications (partner + engineer) | Toolbox gateway connector, `SendEmailV2` (verified end to end in the Foundry skill) | OAuth consent once (Goodall Automation mailbox) | Low |

**Business Central MCP auth: ranked options (45-minute timebox in Phase 0).** The Business Central MCP server (`https://mcp.businesscentral.dynamics.com`, streamable HTTP only) documents **delegated user auth only**: a registered Entra app, no dynamic client registration, admin consent. It also needs routing headers: `TenantId`, `EnvironmentName`, `Company`, and optionally `ConfigurationName`.
1. **Toolbox `UserEntraToken` connection** (audience: Business Central). Requires Foundry in the same tenant as Business Central. Risk: this connection type may not send the routing headers. ~15 min to find out.
2. **Direct from our code:** Agent Framework's `MCPStreamableHTTPTool(url, header_provider=..., http_client=...)` sends the headers, with a delegated token from an Entra app Jacob consents to once (refresh token cached in Key Vault). Works anywhere. It's demo-grade auth; the production story is on-behalf-of the signed-in engineer. ~30 min.
3. **Fallback:** the Business Central REST API v2.0 with service-to-service auth, wrapped as plain function tools. Guaranteed to work, but we lose "ERP over MCP". MCP is still used for GitHub, Search and Outlook.

**Tenant:** move the Foundry project to the **Goodall Automation** tenant in Phase 0, where Business Central and the Outlook mailbox live. One identity world; options 1 and 2 both get simpler.

## 8. What the agent produces

```
northwind-integrations/                      (GitHub repo; the agent's output)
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

Short fictional Northwind docs we write, stored in Blob and indexed in Azure AI Search. The planner, builders and reviewers must cite them as `doc#section`.

| Doc | Covers |
|---|---|
| `integration-standards.md` | Project layout, naming, idempotency keys, retries/backoff, structured logging, error contract, versioning |
| `security-checklist.md` | Auth patterns, secrets in Key Vault only, input validation, PII handling |
| `bc-api-playbook.md` | Which Business Central entities we use, the `externalDocumentNumber` convention, shipping, **known API gaps** |
| `testing-standards.md` | Required tests, contract conformance, fixtures, coverage bar |
| `partner-onboarding-runbook.md` | Board statuses, email templates, SLAs, escalation rules |

## 10. Workflow mechanics (already proven in the skeleton)

- **Fan-out/fan-in:** contract + ERP analysis in parallel; builders sharded across a fixed pool, as with the mockup workers.
- **Group chat:** a custom bounded round-robin (no `agent-framework-orchestrations`, which would bump agent-framework-core from 1.17 to 1.26).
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
- Least-privilege tools per node.
- Read-only Business Central MCP configuration for the agent; the integration runs as a scoped service principal.
- HITL before merge; automatic escalation on deviation.
- Structured outputs between nodes; bounded loops.
- Secret scanning in CI; content-safety guardrail on the model deployment.
- Audit trail: PR, board history and traces.
- Fictional data only.

## 12. Build plan (~10 hours of Jacob's time; Claude writes the code)

| Phase | Hours | Work | Exit criteria |
|---|---|---|---|
| **0. Foundations + spikes** | 2.0 | Move Foundry to Goodall Automation (J+C) · Business Central sandbox, "Northwind Traders" company, MCP configuration (J) · **Business Central MCP auth spike** (J+C) · GitHub org/repo/Project + PAT + toolbox connection with toolsets header (J+C) · AI Search + Blob + KB index (C writes, J runs) · write the Fabrikam contract + KB docs (C) | Toolbox `tools/list` shows search + GitHub (incl. projects); Business Central schema readable from our code; tracking-field gap confirmed or refuted |
| **1. Analysis agents** | 2.0 | `intake`, `contract_analyst`, `erp_analyst`, `integration_planner` real | Fabrikam contract → correct `BuildPlan` with citations, and the gap flagged (not invented) |
| **2. Build + review** | 2.0 | `builder` ×N, `review_panel` (author + 3 reviewers) real | Code + tests generated; the panel catches a planted defect |
| **3. Ship loop** | 2.5 | `publisher`, CI workflow, `test_monitor`, escalation + approval HITL, `release` + email | End to end in the playground: request → draft PR → green CI → approve → merged, board updated, emails sent |
| **4. Evals + observability** | 1.5 | Eval dataset + run, traces verified, one App Insights view | Eval scores table + trace screenshots for the doc |
| After | n/a | Submission document (PDF/Word) + recorded presentation | Guidelines checklist in `CLAUDE.md` all ticked |

**Cut lines if we fall behind (cut in this order):**
1. Email → board + PR comments only.
2. Live Business Central MCP → a one-time schema snapshot.
3. `test_monitor` polling → a manual "check status" turn.
4. Builders sharded → a single builder.

**Stretch (only if ahead):**
- Deploy the adapter on merge (Container Apps/Functions), have a partner simulator make test calls, and verify the records in Business Central via MCP.
- Email intake (Outlook `GetEmailsV2`).
- An AL custom API for the tracking gap via AL-Go for GitHub.
- A GitHub Action callback that resumes the workflow instead of polling.
- A CI auto-fix loop.
- Upgrading to `GroupChatBuilder`.

## 13. Risks

| Risk | Likelihood | Mitigation |
|---|---|---|
| Business Central MCP auth (delegated-only, routing headers) | High | Ranked options §7; fall back to the REST API in 45 min max |
| No Business Central license/sandbox in Goodall Automation | Medium | Check first thing; a 30-day trial is the fallback |
| GitHub Projects toolset not reachable via the toolbox | Medium | Custom-keys connection with an explicit toolsets header; fallback is GitHub Issues + labels as the tracker |
| Waiting on CI inside one hosted turn | Medium | Bounded poll (~3 min); else a "check status" turn |
| gpt-6.2-sol Responses route bug blocks a hosted tool | Low | Toolbox tools are MCP and work over Chat Completions; re-test the route weekly |
| Codegen quality/variance | Medium | Narrow templates in standards docs; review panel; CI gate; evals |
| Scope creep | High | Cut lines above; one node real at a time (CLAUDE.md convention) |

## 14. Decisions for Jacob

1. **Business Central in Goodall Automation**: do you have a license or trial there, and can you create a **sandbox** environment?
2. **Move Foundry to Goodall Automation in Phase 0**: yes?
3. **GitHub**: a free org for the demo (e.g. `northwind-traders-demo`) or your personal account? Classic PAT is OK?
4. **Inbound (RESTlet-style) as the demo pattern**: OK? (Outbound scheduled sync stays a talking point.)
5. **Outlook**: which mailbox sends notifications?

## Sources

- Business Central MCP: [overview](https://learn.microsoft.com/en-us/dynamics365/business-central/dev-itpro/ai/mcp-overview) · [configure](https://learn.microsoft.com/en-us/dynamics365/business-central/dev-itpro/ai/configure-mcp-server) · [non-Microsoft clients](https://learn.microsoft.com/en-us/dynamics365/business-central/dev-itpro/ai/use-mcp-server-non-microsoft)
- Business Central API v2.0: [salesOrder resource](https://learn.microsoft.com/en-us/dynamics365/business-central/dev-itpro/api-reference/v2.0/resources/dynamics_salesorder) · [track packages (UI)](https://learn.microsoft.com/en-ca/dynamics365/business-central/sales-how-track-packages)
- GitHub MCP: [configure toolsets](https://docs.github.com/en/copilot/how-tos/provide-context/use-mcp-in-your-ide/configure-toolsets) · [Projects support](https://github.blog/changelog/2025-10-14-github-mcp-server-now-supports-github-projects-and-more/) · [Projects tools update (Jan 2026)](https://github.blog/changelog/2026-01-28-github-mcp-server-new-projects-tools-oauth-scope-filtering-and-new-features/) · [server configuration](https://raw.githubusercontent.com/github/github-mcp-server/main/docs/server-configuration.md)
- Foundry toolbox: [toolbox docs](https://learn.microsoft.com/azure/foundry/agents/how-to/tools/toolbox) · [MAF toolbox sample](https://github.com/microsoft-foundry/foundry-samples/tree/main/samples/python/hosted-agents/agent-framework/responses/04-foundry-toolbox) · local skill: `.agents/skills/microsoft-foundry/foundry-agent/create/references/use-toolbox-in-hosted-agent.md`, `foundry-tool-catalog.md`
