# CLAUDE.md

**This file is the source of truth for this project.** Make changes here. [AGENTS.md](./AGENTS.md) comes from the azd template and is imported below as baseline Foundry/azd guidance only; where the two disagree, this file wins.

@AGENTS.md

# Agent-a-thon: ERP Integrator

Microsoft Agent-a-thon entry (Level 3 Architect track, "Build production-grade agents on Microsoft technologies"). Prototype day was Dec 3, 2026; submission is around Dec 10. Jacob has the weekend, so there's more than the original 10 hours: put extra time into evals and the write-up, not more features. The goal is a real business tool, not a demo toy. It should also be fun to build.

**Full plan: [docs/erp-integrator-plan.md](docs/erp-integrator-plan.md)** (v2, approved direction). This file has the short version plus everything Claude Code needs to work in the repo. Setup history: [docs/bc-setup-handoff.md](docs/bc-setup-handoff.md).

## Submission (full text: [docs/guidelines.txt](docs/guidelines.txt))
Deliverables: **a document (PDF or Word)** covering solution design, agent architecture, observability, evaluation and workflow, plus **a short recorded presentation**: a demo, the decisions made, and how the course concepts took it from prototype idea to production-ready architecture. Use diagrams and screenshots. Keep it all fictional (CRONUS USA, Fabrikam Logistics); no confidential info on screen. **Crop tenant IDs, session IDs and the work account's sign-in name out of screenshots.**

The guidelines ask for a design; a working, deployed agent is our edge. Checklist, and where each item comes from:
- [ ] Business problem, **intended users** (integration engineer, ops/onboarding manager, 3PL partner), at least 2 specialised agents, the tools/data each agent uses, **why multi-agent beats a single agent**, how information flows. Sources: plan §1–6.
- [ ] **Observability**: which traces and metrics we collect, and how they help diagnose and improve. Plan §11: per-node spans to App Insights (`aif-agent-a-thon-appinsights` already exists), latency/tokens per node, review rounds, escalation rate, approval wait, first-try CI pass rate.
- [ ] **Evaluation**: dataset plus criteria from their list (groundedness, task adherence, tool usage, safety, ...), wired into the dev lifecycle (CI). See "Evals" below.
- [ ] **Governance and reliability**: consistent outputs (structured outputs, bounded loops), safe behaviour (least privilege per node, read-only ERP access, HITL gate, secret scanning), maintainability, grounding through RAG and tools.
- [ ] **End-to-end workflow**: the sequence, what's passed between agents, tool calls and retrieval, the final output, and how it's deployed, monitored, evaluated and improved.
- **Record the demo as soon as the happy path runs end to end**, so a live failure on presentation day can't sink us.
- Video material to keep collecting as we go: the prototype-to-production story (template → gpt-6.2-sol Responses bug → agent-identity RBAC → stubbed graph → pivot to ERP Integrator → Business Central in the same tenant → MAF 1.26 + `GroupChatBuilder` → real nodes), with screenshots.

## Roles
- **Jacob**: architect and engineer. Makes the calls.
- **Claude Code (you)**: writes and fixes code in this repo.
  - When you notice something that should change, or something cool worth adding, go ahead and do it, then say what you did. Jacob would rather step back from a change than miss it.
  - The goal is a working demo submitted to the Agent-a-thon. Prefer improvements that serve the demo, evals or the write-up over new features.
- **Claude (desktop)**: PM and architecture sounding board. Keeps the plan and the diagram.

If something here conflicts with what Jacob says in session, Jacob wins. Update this file when a decision changes.

## The business problem
When a new 3PL partner signs on, an integration engineer spends days turning the partner's API contract into a working ERP integration: map the fields, write and test the endpoints, chase the partner through their testing, and keep a project board current. Jacob does this by hand today in NetSuite (RESTlets the 3PL calls to fetch orders, write back their order ID, and post fulfillments with tracking).

**ERP Integrator** turns that into one agentic workflow. The partner's contract goes in. Out comes reviewed, tested integration code in a pull request, tracked on a GitHub Project. An engineer approves before anything ships, and gets pulled in automatically when something doesn't match.

**Fictional data only.** "Us" is **CRONUS USA, Inc.**, Business Central's demo company (don't rename it). The demo 3PL is **Fabrikam Logistics**. Eval partners: Contoso Freight, Tailspin Fulfillment, etc. No real company names, contracts or data anywhere in this repo.

## Architecture (target; details in plan §5)
One Microsoft Agent Framework (MAF) workflow, hosted as one Foundry hosted agent.

```
intake -> [contract_analyst || erp_analyst] -> integration_planner -> builder xN (fan-out)
       -> review_panel (GroupChatBuilder) -> publisher (draft PR) -> test_monitor
       -> [engineer escalation HITL, if tests deviate] -> human_approval (HITL) -> release
```

- **Inbound, RESTlet-style integration** (the generated FastAPI adapter): `GET /orders?status=ready`, `POST /orders/{no}/acknowledgement` (writes `externalDocumentNumber`), `POST /orders/{no}/shipments` (`shipAndInvoice` + tracking).
- **Least privilege per node:** builders can't push; only `publisher` and `release` write to GitHub; nothing writes to the ERP (the agent's BC MCP configuration is read-only; the generated adapter writes at runtime as a scoped service principal).
- **Grounding:** the partner contract, the live BC schema, and a CRONUS knowledge base (integration standards, security checklist, BC playbook, testing standards, onboarding runbook) in Azure AI Search, cited as `doc#section`.
- **Hard rule:** no node may invent an ERP field. Schema gaps get flagged and escalated.
- **The agent never executes generated code.** CI does.

Patterns on purpose: sequential + concurrent (fan-out/fan-in) + group chat + HITL. Showing that combination is the point of the Architect track.

## Stack
- Python 3.13, `uv`, Microsoft Agent Framework: **agent-framework-core 1.26.0 + agent-framework-orchestrations 1.4.2** (upgraded from 1.17 on 2026-12-04), `WorkflowBuilder`, `GroupChatBuilder`
- Foundry hosted agent, **Responses** protocol. Started from template **Workflow agent (Responses, Agent Framework, Python)** via `azd ai agent init`
- Model: `gpt-6.2-sol` (GlobalStandard, eastus)
- Foundry project: `proj-agent-a-thon` (resource `aif-agent-a-thon`, eastus, subscription "Personal Lab", resource group `Agent-A-Thon`)
- **Dynamics 365 Business Central** trial in the **same Entra tenant as Foundry**: US, v29.1, environment `Production` (demo data; treat as dev, no sandbox), company `CRONUS USA, Inc.`
- **GitHub**: the generated repo (`cronus-integrations`), PRs, Actions CI, and a GitHub Project as the work tracker
- **Foundry toolbox**: one MCP endpoint bundling Azure AI Search (KB) and the GitHub remote MCP (Outlook only if we license a mailbox)
- Azure Blob Storage (KB docs) + Azure AI Search (KB index)
- Auth: `DefaultAzureCredential` / Entra. No keys in code. Never commit `.env`. **Never commit the tenant ID or the work account's sign-in name.** Read the tenant ID from `az account show --query tenantId` or an azd env value.

## Identities and tenant
- **Everything lives in the Entra tenant behind the personal "Personal Lab" subscription.** The Goodall Automation tenant is never used for this project.
- **Jacob's gmail login** is an external guest in that tenant. It owns the Azure subscription and does all Azure and Foundry work. It has **no Business Central license**.
- **The work account** (`jacob@<tenant>.onmicrosoft.com`) is a member Global Admin with MFA. It's the Business Central user. It has **no Azure RBAC** yet, and no M365 mailbox.
- Business Central's delegated MCP auth only accepts a licensed BC user. So if the toolbox passes the caller's token through, the playground and demo have to run as the work account (plan §7).

## Dev loop
```
azd ai agent run                      # run locally (do this before any changes)
azd ai agent invoke --local '<payload>'
azd deploy --preview                  # review config changes before deploying
azd deploy
azd ai agent monitor --follow         # stream logs from the hosted agent
azd ai agent doctor                   # setup / RBAC / permission problems
```

## Plan (phases and exit criteria in plan §12)
1. ✅ Template runs locally, unchanged. (2026-12-03)
2. ✅ Test deploy of the unchanged template to Foundry. (2026-12-03, version 1)
3. ✅ Stub every node and get the graph running end to end, including the HITL pause/resume across turns, locally and hosted. (2026-12-03, version 2; still the polo scenario)
4. ✅ Setup: BC trial in the Foundry tenant (2026-12-03); MAF 1.26 + orchestrations (2026-12-04).
5. **Phase 0a, unblock analysis:**
   - Done (2026-12-05): BC MCP server, read-only configuration `erp-analyst-readonly`, the delegated Entra app, and the auth spike (option 2 proven locally).
   - Done (2026-12-07): Fabrikam contract + 5 KB docs in `data/`.
   - Still to do: Search service + index, the service-to-service app, and hosted BC MCP auth (plan §7).
   - The `bc_metadata` tool is now only a fallback.
6. **Phase 1, analysis agents:** `intake`, `contract_analyst`, `erp_analyst`, `integration_planner`.
7. **Phase 2, build + review:** `builder` ×N, `review_panel` on `GroupChatBuilder`.
8. **Phase 0b, ship-loop setup:** GitHub org/repo/Project, fine-grained PAT, toolbox connection. Email decision.
9. **Phase 3, ship loop:** `publisher`, CI, `test_monitor`, escalation + approval HITL, `release`. Record the demo.
10. **Phase 4, evals + observability.**
11. **Phase 5, submission:** doc + video (2–3 hours).

## Code layout and how the patterns are wired
**The code is still the polo-mockup stub graph** (proven pattern skeleton). Phase 1 renames the nodes and models to the ERP Integrator graph and makes them real one at a time.
- `data/` (repo root): the agent's inputs, all fictional. `partners/fabrikam-logistics/` holds the demo contract and onboarding request. `kb/` holds the master copies of the 5 CRONUS knowledge-base docs; they're uploaded to Blob, which is Azure AI Search's knowledge source, and cited as `doc#section`. `data/README.md` lists what a correct Fabrikam analysis should find. **Keep `kb/bc-api-playbook.md` in step with what the live BC schema shows.**
- `spikes/`: throwaway proofs (`bc_mcp_probe.py`). Not imported by the agent.
- `main.py`: serves `pipeline.build_pipeline_agent()` with `ResponsesHostServer`. Nothing else.
- `pipeline/models.py`: one Pydantic model per hop. **Every model must be passed to `register_checkpoint_type`**, or restoring a checkpoint (e.g. resuming after human approval) fails in the restricted unpickler.
- `pipeline/nodes.py`: one `Executor` per node. Currently stubs with fake data and no model calls.
- `pipeline/workflow.py`: the graph. `WORKFLOW_NAME` keys the hosted checkpoints; bump its suffix when the graph changes shape.
- `pipeline/clients.py`: `make_chat_client()` for LLM-backed nodes (holds the gpt-6.2-sol workaround).
- **Fan-out/fan-in:** `add_fan_out_edges` / `add_fan_in_edges`. A fan-in target's handler takes `list[A | B]`. Data-dependent parallelism (per colorway now, per endpoint package later) uses a fixed pool of workers, each taking `jobs[i::N]`.
- **Group chat:** the stub `ReviewPanel` is a custom bounded round-robin. **Replace it in Phase 2 with `GroupChatBuilder`** (`agent_framework_orchestrations`): `participants`, `selection_func` for deterministic speaker order, `termination_condition` (a callable over `list[Message]`, e.g. unanimous APPROVED), and `max_rounds`. Nest it in the main graph with `WorkflowExecutor(workflow, id=...)`. Check that its output and checkpoint types survive a resume.
- **Human-in-the-loop:** `HumanApproval` yields a summary, then `ctx.request_info(Content.from_function_approval_request(...), Content)`. The hosting layer emits that as an `mcp_approval_request` item and checkpoints the workflow. On the next turn it resumes from the checkpoint and calls the `@response_handler`. `ChatFriendlyWorkflowAgent` (workflow.py) also accepts a plain-text reply ("approve" approves; anything else rejects, with the text kept as notes), because the base `WorkflowAgent` rejects text while a request is pending. That override uses a private hook (`_extract_function_responses`). It still works on core 1.26 (verified 2026-12-04); re-check it on every agent-framework upgrade.
- Workflow state that later nodes need goes through `ctx.set_state`, which is checkpointed. Executor instance attributes are not.

## Evals (judging bait, and genuinely useful; plan §11)
- **Dataset:** 5–8 fictional partner contracts with ground truth (expected operations and field mappings) and planted defects (missing idempotency key, hard-coded secret, wrong mapping, invented ERP field).
- **Schema adherence:** no invented Business Central fields in `BuildPlan` or code.
- **Defect catch rate:** the review panel catches the planted defects.
- **Contract coverage** and **first-try CI pass rate**.
- Foundry evaluators: **groundedness** (citations vs retrieved standards), **task adherence**, **tool-call accuracy**.
- Run on every PR to this repo (GitHub Action + `azd ai eval`); escalated production traces become new cases.

## Conventions
- Keep the workflow graph readable. Each agent's job should be obvious from the node name.
- Structured outputs (Pydantic) between nodes. No passing free text when a schema fits.
- Small commits; get one node working before starting the next.
- **Solo project: work directly on `main`. No feature branches, no PRs for this repo.** (The agent's own output repo, `cronus-integrations`, still uses PRs; that's the product.)
- **Claude Code may commit and push to `main` as it sees fit** (Jacob, 2026-12-07). Before every push, scan the diff for the tenant ID, the BC MCP client ID and the work account's sign-in name (values are in `.env`).
- Ask before changing `azure.yaml` model/deployment settings or anything that triggers Azure provisioning.

## Known issues and workarounds
- **gpt-6.2-sol + Foundry *project* Responses route is broken (found 2026-12-03).** `POST {project_endpoint}/openai/v1/responses` returns HTTP 200 with `output: []` (and rejects `reasoning.effort`). The account route (`https://aif-agent-a-thon.openai.azure.com/openai/v1/responses`) works, and so does Chat Completions on the project route. Symptom: every agent returns empty text, so the next workflow node fails with `Messages are required for chat completions`.
  - Workaround in `pipeline/clients.py` (`make_chat_client`): agents use `OpenAIChatCompletionClient` built on `AIProjectClient(...).get_openai_client()` instead of `FoundryChatClient`. Same endpoint and Entra auth; the hosted server still speaks the Responses protocol to callers.
  - Revisit before relying on Responses-only features (hosted tools such as file search or web search). Quick re-test: call `responses.create` on the project route and check that `output` is non-empty; if it is, switch back to `FoundryChatClient`.
- **The deployed agent's identity needs `Foundry User` at project scope; `azd deploy` does not grant it.** Locally the agent runs as you; hosted, it runs as its own Entra agent identity (`aif-agent-a-thon-proj-agent-a-thon-agent-framework-workflows-responses-AgentIdentity`, principal `e38ff116-14c4-448a-8279-2e08282cbf08`; check with `azd ai agent show <name> --output json` → `instance_identity.principal_id`). Without the role, the playground fails with `401 PermissionDenied ... lacks the required data action .../chat/completions/action`. Grant once per agent; new versions reuse the identity, but re-grant if the agent is deleted and recreated:
  ```powershell
  $sub = az account show --query id -o tsv
  az role assignment create --assignee-object-id <principal_id> --assignee-principal-type ServicePrincipal --role "Foundry User" --scope "/subscriptions/$sub/resourceGroups/Agent-A-Thon/providers/Microsoft.CognitiveServices/accounts/aif-agent-a-thon/projects/proj-agent-a-thon"
  ```
  Later, the same identity will need roles on Blob Storage and AI Search too.
- **Business Central MCP** (working spike: `spikes/bc_mcp_probe.py`; details in plan §7).
  - **Connection:** a delegated token for the work account, with scope `https://mcp.businesscentral.dynamics.com/Financials.ReadWrite.All`, plus the headers `TenantId`, `EnvironmentName`, `Company` and `ConfigurationName`. All the values are in the root `.env`.
  - **400 "MCP Configuration named ... was not found or not active":** the name doesn't match exactly, or the configuration isn't validated and Active (BC page 8350).
  - **Without `ConfigurationName`, the server uses the default configuration,** which exposes every read-only API. Always send the header.
  - **Connections fail intermittently** (`ConnectError`/`ConnectTimeout`, about 1 in 4 from the dev machine), sometimes mid-session after a good `initialize`. Retry each tool call with backoff, reconnecting the session if needed.
  - **Required arguments** the tool descriptions don't stress:
    - `bc_actions_search` needs `SearchMode` (`keyword`|`semantic`) and an `ActionType` array.
    - `bc_data_find_tables` needs `searchMode`.
    - `bc_data_get_table_schema` takes an integer `tableId`; use `nameContains` to filter.
  - **Ground ERP fields on the `_availableFields` list from `bc_actions_describe`, never on an API's description.** The `salesShipments` description claims "tracking details", but no tracking field exists in API v2.0 (plan §4).
- **Business Central trial:** it doesn't expire as long as we stay in the CRONUS demo company (never switch to the 30-day "my company" trial). It's deleted after 45 days unused, so sign in at least weekly.
- `azd ai agent run` local logs show a `ConnectTimeout` to `169.254.169.254`. That's the telemetry library checking whether it runs on an Azure VM; harmless off Azure.

## Known outdated info (don't follow it)
- **Foundry portal Workflows (visual designer) retired Dec 1, 2026.** Existing workflows are view-only. Build workflows in MAF code. Event slides may still show the old designer.
- `agent.yaml` / `agent.manifest.yaml` are deprecated; all hosted-agent config lives in `azure.yaml`.
- `azd init -t Azure-Samples/azd-ai-starter-basic` is the old preview flow; use `azd ai agent init`.
- Template adoption does not offer an existing-model-deployment picker. Check the model in `azure.yaml` against what's actually deployed in the project.
- The Microsoft-provided `CLAUDE.md`/`AGENTS.md` inside the template folder still apply for template-specific details; this file is the project-level context.
