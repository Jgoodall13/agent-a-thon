# CLAUDE.md

**This file is the source of truth for this project.** Make changes here. [AGENTS.md](./AGENTS.md) comes from the azd template and is imported below as baseline Foundry/azd guidance only; where the two disagree, this file wins.

@AGENTS.md

# Agent-a-thon: New Product Onboarding Pipeline

> **Direction change (2026-12-03), pending Jacob's sign-off: "ERP Integrator."** Partner API contract → reviewed, tested integration code in a PR, tracked on a GitHub Project, with HITL. Stack: Dynamics 365 Business Central + GitHub (code, PRs, CI, Projects) + Foundry toolbox (AI Search, GitHub MCP, Outlook). Full plan: [docs/erp-integrator-plan.md](docs/erp-integrator-plan.md). Once approved, it replaces the polo-mockup scenario below. The workflow skeleton in `pipeline/` carries over.

Microsoft Agent-a-thon entry (Level 3 Architect track, "Build production-grade agents on Microsoft technologies"). Prototype day: Dec 3, 2026. About 10 hours of build time after that. Submission is about a week out. The goal is a real business tool, not a demo toy. It should also be fun to build.

## Submission (full text: [docs/guidelines.txt](docs/guidelines.txt))
Deliverables: **a document (PDF or Word)** covering solution design, agent architecture, observability, evaluation and workflow, plus **a short recorded presentation**: a demo, the decisions made, and how the course concepts took it from prototype idea to production-ready architecture. Use diagrams and screenshots. Keep it all fictional (Northwind); no confidential info on screen.

The guidelines ask for a design; a working, deployed agent is our edge. Checklist, and where each item comes from:
- [ ] Business problem, **intended users** (sales rep submits, art lead approves, dev team receives the package), at least 2 specialised agents, the tools/data each agent uses, **why multi-agent beats a single agent**, how information flows. Sources: "The business problem", "Architecture", `pipeline/workflow.py` diagram.
- [ ] **Observability**: which traces and metrics we collect, and how they help diagnose and improve. Plan: per-node spans to App Insights (`aif-agent-a-thon-appinsights` already exists), latency/tokens per node, review rounds, approval/rejection rate and reasons.
- [ ] **Evaluation**: dataset plus criteria from their list (groundedness, task adherence, tool usage, safety, ...), wired into the dev lifecycle (CI). See "Evals" below.
- [ ] **Governance and reliability**: consistent outputs (structured outputs, deterministic compositing), safe behaviour (guardrails, HITL gate), maintainability, grounding through RAG and tools.
- [ ] **End-to-end workflow**: the sequence, what's passed between agents, tool calls and retrieval, the final output, and how it's deployed, monitored, evaluated and improved.
- Video material to keep collecting as we go: the prototype-to-production story (template → gpt-6.2-sol Responses bug → agent-identity RBAC → stubbed graph → real nodes), with screenshots.

## Roles
- **Jacob**: architect and engineer. Makes the calls.
- **Claude Code (you)**: writes and fixes code in this repo.
- **Claude (desktop)**: PM and architecture sounding board. Keeps the plan and the diagram.

If something here conflicts with what Jacob says in session, Jacob wins. Update this file when a decision changes.

## The business problem
At a promotional products company, when sales finds a new vendor product (e.g. a polo shirt) that a client wants on their branded web store, the process is slow and manual:
1. Art pulls the high-res product images (PNG) for every color from the vendor.
2. Art finds the right client logo variant (light/dark, placement, size) from the client's brand guidelines.
3. Art mocks up the logo on every colorway.
4. Everything gets handed to the dev team to build the product listing on the site.

This pipeline automates that path end to end, with a human approval before handoff to dev.

**Use a fictional client and fictional brand assets only.** Working name: **Northwind** (Microsoft's classic sample company). No real client names, logos, or guidelines anywhere in this repo.

## Architecture (target)
A Microsoft Agent Framework (MAF) workflow hosted as a single Foundry hosted agent.

```
Intake -> Product Agent -> Brand Agent (RAG) -> Mockup step (fan-out per color)
       -> Review Panel (group chat) -> Human approval -> Listing Agent -> Output package
```

1. **Intake**: free text from sales ("new polo from vendor X, SKU Y, for Northwind") turned into a structured request (Pydantic model).
2. **Product Agent**: looks up the SKU in the vendor catalog and returns product data, every color option, and image paths.
3. **Brand Agent (RAG)**: Azure AI Search over the client brand guidelines in Blob Storage. Decides the logo variant per color (light vs dark), placement, size, and clear space. Must cite the guideline it used.
4. **Mockup step**: concurrent fan-out, one branch per colorway. **Deterministic compositing with a Pillow function tool**, using placement rules per product type. Do NOT use image-generation models to draw the logo; they distort brand marks. A vision model may QA the composite.
5. **Review Panel (group chat)**: brand-compliance, art-director, and merch agents review the mockups and either approve them or send them back with notes. Needs a hard termination rule (max rounds plus an explicit APPROVED/REJECTED verdict).
6. **Human approval**: a human-in-the-loop gate before anything goes to dev.
7. **Listing Agent**: writes the product title, description, and attributes, then writes a JSON package plus mockups to Blob for the dev team.

Patterns on purpose: sequential + concurrent (fan-out/fan-in) + group chat + HITL. Showing that combination is the point of the Architect track.

## Stack
- Python 3.13, `uv`, Microsoft Agent Framework (`agent-framework`), `WorkflowBuilder`
- Foundry hosted agent, **Responses** protocol
- Started from template: **Workflow agent (Responses, Agent Framework, Python)** via `azd ai agent init`
- Model: `gpt-6.2-sol` (GlobalStandard, eastus)
- Foundry project: `proj-agent-a-thon` (resource `aif-agent-a-thon`, eastus, subscription "Personal Lab"), in its own resource group
- Azure Blob Storage (vendor catalog, brand assets, output packages) + Azure AI Search (brand guidelines index)
- Tools (Search, MCP, etc.) are attached in the Foundry portal toolbox and wired into code. Jacob has done this before, so no scaffolding is needed for it.
- Auth: `DefaultAzureCredential` / Entra. No keys in code. Never commit `.env`.

## Prototype data (keep it fake and local first)
- **Vendor catalog**: a JSON file plus product images in Blob. No live vendor scraping in v1; a real scraper or vendor API is a later stretch goal.
- **Brand guidelines**: a short fictional Northwind brand guide (markdown/PDF) indexed in AI Search.
- **Logos**: fictional Northwind logo PNGs (light and dark variants, transparent background).

## Dev loop
```
azd ai agent run                      # run locally (do this before any changes)
azd ai agent invoke --local '<payload>'
azd deploy --preview                  # review config changes before deploying
azd deploy
azd ai agent monitor --follow         # stream logs from the hosted agent
azd ai agent doctor                   # setup / RBAC / permission problems
```

## Plan
1. ✅ Template runs locally, unchanged. (2026-12-03)
2. ✅ Test deploy of the unchanged template to Foundry, to prove the pipeline. (2026-12-03, version 1)
3. ✅ Prototype: stub every agent as a workflow node with fake outputs and get the graph running end to end. (2026-12-03, version 2: local and hosted, including the HITL pause/resume across turns)
4. Make the nodes real one at a time: Product, Brand (RAG), Mockup tool, Review panel, HITL, Listing.
5. Production polish for judging: tracing, an eval set, guardrails, README with an architecture diagram, demo script.

## Code layout and how the patterns are wired
- `main.py`: serves `pipeline.build_pipeline_agent()` with `ResponsesHostServer`. Nothing else.
- `pipeline/models.py`: one Pydantic model per hop. **Every model must be passed to `register_checkpoint_type`**, or restoring a checkpoint (e.g. resuming after human approval) fails in the restricted unpickler.
- `pipeline/nodes.py`: one `Executor` per node. Currently stubs with fake data and no model calls.
- `pipeline/workflow.py`: the graph. `WORKFLOW_NAME` keys the hosted checkpoints; bump its suffix when the graph changes shape.
- `pipeline/clients.py`: `make_chat_client()` for LLM-backed nodes (holds the gpt-6.2-sol workaround).
- **Fan-out/fan-in:** `add_fan_out_edges` / `add_fan_in_edges`. A fan-in target's handler takes `list[A | B]`. Per-colorway parallelism uses a fixed pool of `MockupWorker`s, each taking `jobs[i::N]`, because the number of colors is data-dependent.
- **Group chat:** `ReviewPanel` is a custom executor running a bounded round-robin among reviewers. It stops on unanimous APPROVED, or REJECTED after `MAX_REVIEW_ROUNDS`. `GroupChatBuilder` lives in `agent-framework-orchestrations`, which would bump `agent-framework-core` 1.17 → 1.26; deferred on purpose.
- **Human-in-the-loop:** `HumanApproval` yields a summary, then `ctx.request_info(Content.from_function_approval_request(...), Content)`. The hosting layer emits that as an `mcp_approval_request` item and checkpoints the workflow. On the next turn it resumes from the checkpoint and calls the `@response_handler`. `ChatFriendlyWorkflowAgent` (workflow.py) also accepts a plain-text reply ("approve" approves; anything else rejects, with the text kept as notes), because the base `WorkflowAgent` rejects text while a request is pending. That override uses a private hook; re-check it when upgrading agent-framework.
- Workflow state that later nodes need (`request`, `plan`, `verdict`) goes through `ctx.set_state`, which is checkpointed. Executor instance attributes are not.

## Evals (judging bait, and genuinely useful)
- Brand Agent: pick the correct logo variant per shirt color (ground truth table).
- Review Panel: plant guideline violations in mockups (wrong logo variant, bad placement) and measure the catch rate.
- Listing Agent: required fields present, no invented specs.

## Conventions
- Keep the workflow graph readable. Each agent's job should be obvious from the node name.
- Structured outputs (Pydantic) between nodes. No passing free text when a schema fits.
- Small commits; get one node working before starting the next.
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
- `azd ai agent run` local logs show a `ConnectTimeout` to `169.254.169.254`. That's the telemetry library checking whether it runs on an Azure VM; harmless off Azure.

## Known outdated info (don't follow it)
- **Foundry portal Workflows (visual designer) retired Dec 1, 2026.** Existing workflows are view-only. Build workflows in MAF code. Event slides may still show the old designer.
- `agent.yaml` / `agent.manifest.yaml` are deprecated; all hosted-agent config lives in `azure.yaml`.
- `azd init -t Azure-Samples/azd-ai-starter-basic` is the old preview flow; use `azd ai agent init`.
- Template adoption does not offer an existing-model-deployment picker. Check the model in `azure.yaml` against what's actually deployed in the project.
- The Microsoft-provided `CLAUDE.md`/`AGENTS.md` inside the template folder still apply for template-specific details; this file is the project-level context.