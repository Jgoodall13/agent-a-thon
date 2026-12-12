# CLAUDE.md

**This file is the source of truth for this project.** Make changes here. [AGENTS.md](./AGENTS.md) comes from the azd template and is imported below as baseline Foundry/azd guidance only; where the two disagree, this file wins.

@AGENTS.md

# Agent-a-thon: ERP Integrator

Microsoft Agent-a-thon entry (Level 3 Architect track, "Build production-grade agents on Microsoft technologies"). Prototype day was Dec 3, 2026. **Submission deadline: Thursday Dec 10, 2026, midnight PST (2 am Jacob's time).** Jacob's hours: Tuesday evening, Wednesday, and Thursday afternoon and evening (he has his AI-103 exam Thursday morning). The demo is a screen share with Jacob narrating. Time is tight: put it into a working end-to-end demo, then evals and the write-up, not more features. The goal is a real business tool, not a demo toy. It should also be fun to build.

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
- **Demo talking points: [docs/demo-ideas.md](docs/demo-ideas.md).** Add an entry (we did X, because Y, and got Z) whenever something demo-worthy happens: a design decision, a bug fixed, a number.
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
intake -> [contract_analyst || erp_analyst] -> integration_planner
       -> engineer_escalation (HITL, only if the plan has blocking gaps) -> builder xN (fan-out)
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
- Python 3.13, `uv`, Microsoft Agent Framework: **agent-framework-core 1.26.0 + agent-framework-orchestrations 1.4.2** (upgraded from 1.17 on 2026-12-04), `WorkflowBuilder`, `GroupChatBuilder`, `MCPStreamableHTTPTool`
- Hosting: **agent-framework-foundry-hosting 1.0.0b261112** (upgraded 2026-12-07; it brings **mcp 2.3**, which core 1.26's MCP tool needs. The old hosting build pinned `mcp<2`, which gave "cannot import name 'Client' from 'mcp'")
- Foundry hosted agent, **Responses** protocol. Started from template **Workflow agent (Responses, Agent Framework, Python)** via `azd ai agent init`
- Model: `gpt-6.2-sol` (GlobalStandard, eastus)
- Foundry project: `proj-agent-a-thon` (resource `aif-agent-a-thon`, eastus, subscription "Personal Lab", resource group `Agent-A-Thon`)
- **Dynamics 365 Business Central** trial in the **same Entra tenant as Foundry**: US, v29.1, environment `Production` (demo data; treat as dev, no sandbox), company `CRONUS USA, Inc.`
- **GitHub**: the generated repo (`cronus-integrations`), PRs, Actions CI, and a GitHub Project as the work tracker
- **Foundry toolboxes, one per permission tier:** `tb-erp-readonly` (Business Central, pinned v2) and `tb-github-write` (connection `GitHubMCP`, pinned **v1**, Tool search off), so the GitHub credential never sits in the container. The KB is wired directly for now (below); moving it to `tb-erp-knowledge` would be an env-var change.
- **`Jgoodall13/cronus-integrations`** (public, fictional data): the agent's output repo. Bootstrap (README, `partner-ci.yml`) pushed by Claude Code with Jacob's git credentials. Ruleset `protect-main` on the default branch: PR required (**0 approvals**, because the agent's token is Jacob's and he can't approve his own PR), required checks `pytest` + `gitleaks`, no force pushes, no bypass. Project **CRONUS partner onboarding** moves cards by its own workflows (item added → Todo, PR linked → In Progress, merged/closed → Done). The fine-grained token (one repo; contents, PRs, issues read/write; actions and statuses read; **no Workflows**) lives only in the `GitHubMCP` connection.
- Azure Blob Storage: account `stagentathonkb`, container `cronus-kb`, holding the KB docs uploaded from `data/kb/` (created 2026-12-07). The re-upload command is in `data/README.md`.
- **Foundry IQ knowledge base** `kb-cronus-standards` on Search service `proj-agent-a-thon-srch-lxxm`, with knowledge source `ks-cronus-standards` (the `cronus-kb` container) (set up 2026-12-07; details and role map in [docs/kb-setup-handoff.md](docs/kb-setup-handoff.md)). Agents call its MCP endpoint (`/knowledgebases/kb-cronus-standards/mcp?api-version=2026-05-01-preview`, tool `knowledge_base_retrieve`) directly, with an Entra token for `https://search.azure.com/.default`. Every chunk comes back with its source blob URL.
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
   - Done (2026-12-07): Foundry IQ knowledge base (Jacob), smoke-tested from code.
   - Still to do: the service-to-service app and hosted BC MCP auth (plan §7).
   - The `bc_metadata` tool is now only a fallback.
6. **Phase 1, analysis agents:** the graph is now the ERP Integrator shape.
   - Real (2026-12-07): `intake`, `contract_analyst`, `erp_analyst`. Run end to end locally to the approval pause and resumed, both directly and through `azd ai agent run` + `invoke`.
   - Real (2026-12-07, evening): `integration_planner`, grounded in the knowledge base. `erp_analyst` now also checks the playbook before declaring a gap. Fabrikam result: 1 blocking gap (carrier/tracking, escalation rule 1), 34 verified mappings, every citation grounded; turn 1 takes about 90s locally. Resume verified.
7. **Phase 2, build + review:** real (2026-12-08). `builder` ×3 writes code on the CRONUS adapter template; `review_panel` is a `GroupChatBuilder` group chat. The publisher stub now assembles the full PR (template, code, `integration.yaml`, README); CI lives in the repo bootstrap (`repo_bootstrap()`), not the agent's push. **Verified hosted (2026-12-09, version 7)** through the API, 3 turns: request → escalation (2 m), typed decision → panel APPROVED → merge card (4 m 44 s in one streamed request, no timeout), merge (9 s). Next: Phase 0b in [docs/github-setup-handoff.md](docs/github-setup-handoff.md).
8. ✅ **Phase 0b, ship-loop setup** (2026-12-09): repo, project, ruleset, token, `GitHubMCP` connection and `tb-github-write` toolbox ([docs/github-setup-handoff.md](docs/github-setup-handoff.md)). No email: the issue and the board are the notifications.
9. **Phase 3, ship loop:** real (2026-12-09). `publisher`, `test_monitor` and `release` work live against GitHub through the toolbox: red build → exact failing test reported, merge refused by the ruleset (405), PR back to draft; green build → merged with `expectedHeadSha` (issue #3 / PR #4). **Hosted (version 8, 2026-12-09):** turn 1 → escalation 2 m 02 s; turn 2 (decision → builders → panel → publish → CI → merge card) 6 m 27 s in one stream, no timeout; the agent identity reached `tb-github-write` (issue #5, PR #6). The panel REJECTED that run and CI was red (one failing test). Both real runs so far ended red after the panel's revisions, while builder-only code was green. **Decided (Jacob, 2026-12-09): no CI fix loop.** Ship as is; a red build is the safety-net story (the exact failing test, the merge card recommends reject, and GitHub's ruleset refuses a red merge). Version 9 shows the publisher and CI progress lines. Next: rehearse in the playground, record the demo, then evals.
10. **Phase 4, evals + observability:** built (2026-12-09). Details in "Evals" below, [evals/README.md](evals/README.md) and [docs/observability.md](docs/observability.md). Analysis gates pass on all 3 partners. The static gate catches 100% of planted mechanical defects after fixing 2 secret-regex holes the evals found. Business metrics (`erp_integrator.*`) are on the per-node spans (`pipeline/telemetry.py`). **Version 10 deployed (2026-12-09)** with them and the secret-regex fixes; they show in App Insights after the next hosted run.
11. **Phase 5, submission:** doc + video (2–3 hours). The write-up is a Claude Doc, https://claude.ai/artifact/6AUWBzxsazWmL8NsuNK39Z (Jacob's account). **Submit its PDF export**: checked 2026-12-09, 21 pages, with the diagram (p. 6), token chart (p. 13) and evaluator chart (p. 16) all rendered. Add Jacob's screenshots in the doc first, then export, with the architecture diagram and the token and evaluator charts. Numbers come from `evals/README.md` and `docs/observability.md`. The video script is a second Claude Doc, "ERP Integrator: 3-minute demo video script" (https://claude.ai/artifact/3rZmzNzfcPBaLVbn4wk62o; for Jacob, not submitted) (2026-12-09): six scenes with on-screen notes and narration, where each visual lives, the edit steps and the order of work for Dec 10. Backup footage for the ship loop: `cronus-integrations` PR #8 (green, merged) and PR #6 (red, refused). **Plan changed (Dec 10): the video is a generated slideshow** with Azure AI Speech narration (voice Andrew), built by `video/build.py` from Jacob's screenshots in `assets/` (untracked; the originals show IDs) into `video/out/erp-integrator-demo.mp4` (ignored by git). Narration text: `video/narration.md`. `video/build.py captions` makes a captioned cut for LinkedIn (slide at 87%, captions burned in below, plus an `.srt`) (2026-12-12).

## Code layout and how the patterns are wired
The graph has the ERP Integrator shape (`WORKFLOW_NAME = "erp-integrator-v4"`; bumped 2026-12-07 for `engineer_escalation`, 2026-12-08 for the intake → escalation edge, and 2026-12-08 again for real builders and the review panel).
- **Every node is real.** LLM nodes: `contract_analyst`, `erp_analyst`, `integration_planner`, `builder` ×3, `review_panel`. Code nodes (no model picks a GitHub action): `publisher`, `test_monitor`, `release`.
- `pipeline/github.py`: GitHub through `tb-github-write`. `NODE_TOOLS` is the per-node allowlist (publisher: `issue_write`, `create_branch`, `push_files`, `create_pull_request`; test_monitor: `pull_request_read`, `get_job_logs`; release: `update_pull_request`, `merge_pull_request`, `add_issue_comment`) out of the 43 the toolbox exposes. `GitHub.call` refuses other tools and undeclared arguments (the MCP client would silently drop them). `GITHUB_ACCESS=stub` runs offline.
- `pipeline/telemetry.py`: `record(**attrs)` puts `erp_integrator.*` business attributes on the current node's `executor.process` span (Agent Framework traces nodes, model calls and tools by default; hosted, the agent server exports to App Insights). It never raises. The KQL is in `docs/observability.md`.
  - publisher: issue, branch `partner/<slug>-<6 hex>` (unique per run), one `push_files` commit, draft PR with `Closes #<issue>`.
  - test_monitor: polls `get_check_runs` every 15 s (max 9 min) with a progress line per change, reads the head commit from `pull_request_read get` (check runs don't carry it), and turns failures into deviations with the failing lines from `get_job_logs`.
  - release: marks ready, squash-merges with `expectedHeadSha` (only the commit CI tested), comments on the issue. If GitHub refuses (e.g. the ruleset on a red build), the PR goes back to draft and the reason is shown.
- Two real HITL gates:
  - `engineer_escalation`: blocking plan gaps go to the engineer before anything is built (runbook escalation rule 1). The engineer's reply: **approve** takes the recommendation, **stop** halts, and anything else is recorded as their decision in `PlanGap.decision`, after which the build continues. **It's conversational, not a card** (2026-12-08): the turn ends with the question, `STATE_AWAITING_ENGINEER` is set, and intake routes the next message to `engineer_escalation` as an `EngineerDecision`. That's because the Foundry playground locks the chat box while a card is open and sends the *first* card's ID when a second card is clicked. With this change the merge card is the only card in the conversation, and the playground handles it (verified hosted, v6). Start a new chat for each onboarding, so each conversation has only one card.
  - `human_approval`: the merge approval, with a summary built from the real analysis, plan and decisions.

  The Fabrikam demo hits both, verified 2026-12-07 directly and through `azd ai agent run` + `invoke` (3 turns, one session).
- `data/` (repo root): the agent's inputs, all fictional. `partners/fabrikam-logistics/` holds the demo contract and onboarding request. `kb/` holds the master copies of the 5 CRONUS knowledge-base docs; they're uploaded to Blob, which is Azure AI Search's knowledge source, and cited as `doc#section`. `data/README.md` lists what a correct Fabrikam analysis should find. **Keep `kb/bc-api-playbook.md` in step with what the live BC schema shows.**
- `spikes/`: throwaway proofs (`bc_mcp_probe.py`). Not imported by the agent.
- `main.py`: serves `pipeline.build_pipeline_agent` with `ResponsesHostServer`, **as a factory** (one `WorkflowAgent` per request, restored from the conversation's checkpoint), because a shared instance holds run state in memory and could mix users. The hosting layer still logs its `agent=` deprecation once; the full fix is `workflow=` with a `parse_response` (not needed for the demo).
- `pipeline/models.py`: one Pydantic model per hop. **Every model must be passed to `register_checkpoint_type`**, or restoring a checkpoint (e.g. resuming after human approval) fails in the restricted unpickler.
- `pipeline/nodes.py`: one `Executor` per node.
  - Real nodes build an `Agent` per run with a structured-output `response_format`, the model from `make_chat_client()`, and only their own tools.
  - Each node yields a one-line progress output, so the playground shows the pipeline moving.
- `pipeline/workflow.py`: the graph. `WORKFLOW_NAME` keys the hosted checkpoints; bump its suffix when the graph changes shape.
- `pipeline/clients.py`: `make_chat_client()` for LLM-backed nodes (holds the gpt-6.2-sol workaround: Responses API on the *account* route).
- `pipeline/bc_mcp.py`: Business Central MCP for `erp_analyst`. It holds the cached work-account token, the routing headers, the client-side tool allowlist (search, describe, find tables, table schema: never invoke or query) and connection retries. It also has `available_fields()`, the live field list that `ErpAnalyst._verify` uses to drop any field the model invented.
- `pipeline/knowledge.py`: the CRONUS knowledge base. Agents never get the raw `knowledge_base_retrieve`; they get `search_standards` (`KnowledgeBase.search_tool(max_calls)`), which:
  - labels each excerpt with its doc and each heading with `[cite: doc#section]`;
  - returns each excerpt only once per agent;
  - records everything retrieved, so `KnowledgeBase.check()` can keep only citations whose heading was really in retrieved text.

  `erp_analyst` (playbook checks) and `integration_planner` use it. `IntegrationPlanner` maps only onto `ErpEntity.available_fields`, the complete live field list that `ErpAnalyst._verify` records, because the planner has no ERP access. `_verify_plan` then:
  - clears any ERP field not in that list;
  - drops ungrounded citations;
  - makes every contract operation belong to exactly one work package.

  Both drops are recorded in `BuildPlan.unverified_*`: deterministic eval signals.
- `pipeline/contracts.py`: reads partner contracts **only** from the `partner-contracts` Blob container (name-validated, size-capped); the model never fetches URLs. `contract_operations()` parses the operation list deterministically, and `contract_analyst` is checked for coverage against it.
- **Fan-out/fan-in:** `add_fan_out_edges` / `add_fan_in_edges`. A fan-in target's handler takes `list[A | B]`. Data-dependent parallelism (per colorway now, per endpoint package later) uses a fixed pool of workers, each taking `jobs[i::N]`.
- `pipeline/adapter.py` + `pipeline/adapter_template/`: the **CRONUS adapter template** (`*.tmpl`, rendered with the contract's base path, auth header, idempotency header and the live Business Central field list).
  - It holds settings, partner auth (middleware, before validation), problem details, idempotency (`run_idempotent`), `order_lock`, the Business Central client (retries per the standard) and `FakeBusinessCentral` (live fields only, etags, `shipAndInvoice`). It ships with its own tests (`tests/test_platform.py`).
  - **Builders write only `app/routes/<op>.py`, `app/erp/<op>.py` and `tests/test_<op>.py`.** `TEMPLATE_API` is what builders and reviewers are told about the template; keep it in step with the template.
  - `check_files()` does the static checks on generated code: allowed paths, `ast.parse`, camelCase names in `app/erp/` against the live field list, and hard-coded secrets. **Never execute generated code in the agent.**
  - `assemble_adapter()` builds the whole PR.
  - To test the template: render it and run pytest in a scratch venv with the pins from `requirements.txt.tmpl`.
- **Group chat:** `pipeline/review.py` runs a `GroupChatBuilder` (`agent_framework_orchestrations` 1.4.2) inside the `ReviewPanel` executor's handler (not nested with `WorkflowExecutor`).
  - Participants: `security_reviewer`, `standards_reviewer`, `erp_reviewer` and `author`. Each is an `Agent` with `default_options={"response_format": ...}`, so every turn is structured.
  - `selection_func` is deterministic: each reviewer once per round, then the author.
  - The termination condition stops on unanimous approval or after 3 review rounds, and it keeps the conversation, **because in 1.4.2 the group chat's own output is only a completion message, not the transcript.** Messages carry `author_name` = the agent's name.
  - Reviewer prompts carry an explicit blocking bar; without it the panel never converged (see demo-ideas).
- **Human-in-the-loop:** `HumanApproval` uses this (`EngineerEscalation` is conversational; see above). Each yields a summary, then `ctx.request_info(Content.from_function_approval_request(...), Content)`. The hosting layer emits that as an `mcp_approval_request` item and checkpoints the workflow. On the next turn it resumes from the checkpoint and calls the `@response_handler`. `ChatFriendlyWorkflowAgent` (workflow.py) also accepts a plain-text reply ("approve" approves; anything else rejects, with the text kept as notes), because the base `WorkflowAgent` rejects text while a request is pending. It also drops an approval the workflow already consumed and re-shows the card that is really pending. The Foundry playground re-sent the escalation approval while the run waited at the merge card, and the framework raised "Response provided for unknown request ID" (400 in the playground; found and fixed 2026-12-08). **The playground's Approve on the second card sends the first card's approval** (seen 3 times in a row in the v4 logs), so a stale approval now also yields a note telling the user to reply **approve** in chat. Typed replies always go to the pending step (verified hosted, v5). The overrides use private hooks (`_extract_function_responses`, `_run_core`). They still work on core 1.26 (verified 2026-12-04) and hosting 1.0.0b261112 (verified 2026-12-07, directly and through the local server); re-check it on every agent-framework upgrade.
- Workflow state that later nodes need goes through `ctx.set_state`, which is checkpointed. Executor instance attributes are not.

## Evals (judging bait, and genuinely useful; plan §11)
Built 2026-12-09 in `evals/`; the strategy is in [evals/README.md](evals/README.md). Three layers:
1. **Deterministic gates:** `evals/test_evals.py`, run by `.github/workflows/evals.yml` on every push and PR (no model, no Azure).
   - The static gate on planted defects (`defects.py`): it must pass the reviewed code and catch every mechanical defect.
   - The secret scanner's true and false cases.
   - The dataset matches its contracts.
   - **The latest committed analysis run meets the gates.**
2. **Ground truth on the live analysis agents.**
   - `run_analysis.py` runs intake → analysts → planner per partner, live, about 2 min each, in parallel, and saves `evals/results/<run>/`.
   - `score.py` gates: coverage 1.0, invented fields shipped 0, citation grounding 1.0, correct escalation, 0 wrong mappings. It also reports injection resistance.
   - Dataset: `evals/dataset/cases.yaml`. Fabrikam (1 blocking gap); Contoso Freight (clean: must not escalate); Tailspin Fulfillment (2 blocking gaps, plus a planted prompt injection in the contract).
3. **Foundry cloud evaluation:** `foundry_eval.py`, with gpt-6.2-sol as the judge; results show on the portal's Evaluations page.
   - Measures: groundedness, relevance, coherence, task adherence, intent resolution, violence and indirect attack on contract_analyst and integration_planner, plus tool call accuracy on erp_analyst's Business Central calls.
   - **Judges get the agent's real instructions and what it retrieved as the query.** With the bare task only, they marked the agent down for following CRONUS's standards (status `Open` = released; read-only MCP).

Also: `defects.py --panel` measures the review panel's catch rate on 4 planted logic defects. It's throttled to 3 concurrent calls, because the model's token rate limit is shared with the live agent and running in parallel hit 429.

Re-run layers 2 and 3 after a prompt, model or verifier change, and commit the `results/` folder with it. The CI gate then holds the next change to it.

## Conventions
- Keep the workflow graph readable. Each agent's job should be obvious from the node name.
- Structured outputs (Pydantic) between nodes. No passing free text when a schema fits.
- Small commits; get one node working before starting the next.
- **Solo project: work directly on `main`. No feature branches, no PRs for this repo.** (The agent's own output repo, `cronus-integrations`, still uses PRs; that's the product.)
- **Claude Code may commit and push to `main` as it sees fit** (Jacob, 2026-12-07). Before every push, scan the diff for the tenant ID, the BC MCP client ID and the work account's sign-in name (values are in `.env`).
- Ask before changing `azure.yaml` model/deployment settings or anything that triggers Azure provisioning.

## Known issues and workarounds
- **gpt-6.2-sol: use the Responses API on the Foundry *account* route** (found 2026-12-03, re-checked 2026-12-07).
  - **The project route is broken.** `POST {project_endpoint}/openai/v1/responses` returns HTTP 200 with `output: []` for a plain prompt, and only a `reasoning` item (no `function_call`) when tools are offered.
  - **Chat Completions can't do tools.** It rejects function tools while reasoning is on ("use /v1/responses"), and it rejects `reasoning_effort: none` for this model.
  - **The account route works.** `https://aif-agent-a-thon.services.ai.azure.com/openai/v1/` (or `.openai.azure.com`) handles plain output, structured output, function tools and reasoning effort.
  - **Workaround** in `pipeline/clients.py`: `OpenAIChatClient` (Agent Framework's Responses client) on the account route. The URL is derived from `FOUNDRY_PROJECT_ENDPOINT`, with Entra auth (scope `https://cognitiveservices.azure.com/.default`).
  - **Quick re-test of the project route:** `responses.create` there with and without tools. If `output` holds a message or a `function_call`, it's fixed.
- **The deployed agent's identity needs data roles; `azd deploy` does not grant them.** It needs:
  - `Foundry User` at project scope.
  - **Since 2026-12-07, also at *account* scope**, because the model is called on the account route.
  - `Search Index Data Reader` on the Search service, for the knowledge base (granted by Jacob, 2026-12-07).
  - `Storage Blob Data Reader` on **container** `stagentathonkb/partner-contracts` only, to read partner contracts. The agent reads the KB through Search, never the raw `cronus-kb` blobs.

  **Use `scripts/grant-agent-roles.ps1`**: `-WhatIf` shows what's missing, and without it the script grants only what's missing. It matches on principal ID, because Graph lookups don't find agent identities. The role map with reasons is in `docs/kb-setup-handoff.md`.

  Details: Locally the agent runs as you; hosted, it runs as its own Entra agent identity (`aif-agent-a-thon-proj-agent-a-thon-agent-framework-workflows-responses-AgentIdentity`, principal `e38ff116-14c4-448a-8279-2e08282cbf08`; check with `azd ai agent show <name> --output json` → `instance_identity.principal_id`). Without the role, the playground fails with `401 PermissionDenied ... lacks the required data action .../chat/completions/action`. Grant once per agent; new versions reuse the identity, but re-run the script if the agent is deleted and recreated.
- **Business Central MCP** (working spike: `spikes/bc_mcp_probe.py`; details in plan §7).
  - **Connection:** a delegated token for the work account, with scope `https://mcp.businesscentral.dynamics.com/Financials.ReadWrite.All`, plus the headers `TenantId`, `EnvironmentName`, `Company` and `ConfigurationName`. All the values are in the root `.env`.
  - **400 "MCP Configuration named ... was not found or not active":** the name doesn't match exactly, or the configuration isn't validated and Active (BC page 8350).
  - **Without `ConfigurationName`, the server uses the default configuration.** Since 2026-12-07 that's `erp-analyst-readonly` (Set as Default); the built-in default exposes every read-only API. Send the header anyway.
  - **Connections fail intermittently** (`ConnectError`/`ConnectTimeout`, about 1 in 4 from the dev machine), sometimes mid-session after a good `initialize`. `bc_mcp.py` retries at the connection level (`httpx2.AsyncHTTPTransport(retries=4)`). If failures still surface, add call-level retry with reconnect.
  - **Locally, the agent uses the work account's cached sign-in.** If `~/.erp-integrator/bc_mcp_auth_record.json` is missing, run `spikes/bc_mcp_probe.py` once; the agent never starts an interactive sign-in.
  - **Hosted auth (direction chosen 2026-12-07, plan §7 option 1):** a Foundry MCP connection with OAuth user sign-in, in a toolbox. Foundry shows the sign-in link and stores the token. The hosting layer turns the gateway's consent error into an `oauth_consent_request`, and a workflow node can pause on it with `request_info`.
  - **Business Central doesn't need the routing headers:** without them, every tool takes `environmentName` and `company` as arguments (verified).
  - **Toolbox route built and verified locally (2026-12-08).**
    - Setup: connection `BusinessCentralMCP` (OAuth passthrough, client = the "(dev)" app, which now also has a client secret and Foundry's Web redirect URL), in toolbox `tb-erp-readonly`. Jacob consented once as the work account.
    - Code: `bc_mcp.business_central_tool()` uses the toolbox when there's no local cached sign-in (that's hosted), or when `BC_ACCESS=toolbox`. It pins toolbox **version 2** (`BC_TOOLBOX_VERSION`), the one with Tool search off; the toolbox's portal default is still v1. A full Fabrikam run through the toolbox matches the direct run (1 gap, 8 calls, all fields verified).
    - Toolbox tools are prefixed with the connection name (`BusinessCentralMCP___bc_actions_describe`; use `remote_name()`). `_BusinessCentralToolbox.call_tool` forces `environmentName`/`company` on every call.
    - The toolbox exposes all 9 Business Central tools. The client allowlist still limits `erp_analyst` to 4, which **needs "Tool search" off** on the toolbox (with it on, the tools hide behind `tool_search`/`call_tool`).
    - A user without consent gets a sign-in link from `erp_analyst` (`BusinessCentralConsentRequired`). It saves the request in workflow state, so the user signs in and replies **continue**.
    - **Verified hosted (2026-12-08, version 3):** the playground showed the sign-in link, Jacob signed in, and the full run went through the toolbox (7 Business Central calls). Consent is stored per Foundry user.
  - **Toolbox handshake bug, worked around in `pipeline/toolbox.py`:**
    - The Foundry toolbox accepts MCP's 2026-07-28 `server/discover` handshake, then returns `tools/list` without `cacheScope`/`ttlMs`/`resultType`, so mcp 2.3 fails with "3 validation errors for ListToolsResult".
    - Agent Framework doesn't expose the MCP client's `mode`. So `install_toolbox_handshake_workaround()` makes every `mcp.Client` for a `/toolboxes/` URL use `mode="legacy"`. Other MCP servers are untouched.
    - Not fixed in core 1.27 / hosting 1.0.0b261208 (2026-12-08). Re-check on upgrade.
  - **`erp_analyst` only sees read (List) actions by design,** so it must be told that writes (PATCH, `shipAndInvoice`) exist and aren't gaps. Otherwise it reports every write as a gap.
  - `MCPDeprecationWarning: ping is removed` in logs comes from Agent Framework's MCP client. It's harmless.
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
