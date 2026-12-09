# ERP Integrator: architecture as built

This is the source for the design diagrams in the write-up. It is drawn from the code (`pipeline/workflow.py`, `pipeline/nodes.py`), so it shows what runs, not what was planned. Dashed boxes are still stubs. Plan §5 has the original target design.

## Agent workflow and the systems each agent uses

One Microsoft Agent Framework workflow, served as one Foundry hosted agent (Responses protocol).

```mermaid
flowchart LR
    REQ(["Onboarding request<br/>(chat)"]) --> intake

    subgraph HOSTED["Foundry hosted agent: one Agent Framework workflow"]
        direction LR
        intake["intake<br/><i>request → OnboardingRequest</i>"]
        CA["contract_analyst<br/><i>→ ContractSpec</i>"]
        EA["erp_analyst<br/><i>→ ErpContext</i>"]
        PL["integration_planner<br/><i>→ BuildPlan</i>"]
        ESC[/"engineer_escalation<br/>HITL: blocking gaps<br/>(typed decision)"/]
        B1["builder 1"]:::stub
        B2["builder 2"]:::stub
        B3["builder 3"]:::stub
        RP{{"review_panel<br/>group chat"}}:::stub
        PUB["publisher<br/><i>draft PR</i>"]:::stub
        TM["test_monitor<br/><i>CI results</i>"]:::stub
        HA[/"human_approval<br/>HITL: merge"/]
        REL["release"]:::stub

        intake --> CA & EA
        intake -.->|engineer's reply| ESC
        CA & EA --> PL
        PL --> ESC
        ESC --> B1 & B2 & B3
        B1 & B2 & B3 --> RP
        RP --> PUB --> TM --> HA --> REL
    end

    BLOB[("Blob: partner-contracts<br/>read-only, one container")]
    BC[("Business Central<br/>MCP, read-only config<br/>via Foundry toolbox, per-user OAuth")]
    KB[("Foundry IQ knowledge base<br/>Azure AI Search<br/>CRONUS standards")]
    GH[("GitHub<br/>repo · PR · Actions · Project<br/>via tb-github-write")]:::stub
    LLM(["gpt-6.2-sol<br/>Responses API"])

    CA -.->|reads| BLOB
    EA -.->|4 schema tools| BC
    EA -.->|playbook| KB
    PL -.->|standards| KB
    PUB -.->|writes| GH
    TM -.->|reads CI| GH
    REL -.->|merges| GH
    REL --> OUT(["PR merged<br/>board → Partner Testing"])

    classDef stub stroke-dasharray: 5 5
```

Every LLM-backed node calls `gpt-6.2-sol`, and each builds its own agent with only its own tools. Each hop passes a Pydantic model (in italics above), never free text.

## Orchestration patterns

| Pattern | Where | Why |
| --- | --- | --- |
| Sequential | intake → … → release | Each step needs the previous step's structured output. |
| Concurrent (fan-out/fan-in) | `contract_analyst` ‖ `erp_analyst` → `integration_planner` | The contract and the ERP are independent, so analysing them in parallel saves time. The planner waits for both. |
| Concurrent (data-parallel) | `builder` ×3, one per work package (`jobs[i::N]`) | Each package (endpoint) is built independently. |
| Group chat | `review_panel`: author + security, standards and ERP-expert reviewers (`GroupChatBuilder`, Phase 2) | Several specialist reviewers, deterministic speaker order, bounded rounds, unanimous approval to pass. |
| Human in the loop | `engineer_escalation` (blocking gaps, a typed decision), `human_approval` (merge, an approval card via `request_info`) | An engineer decides before anything is built and approves before anything ships. Between turns the run waits in checkpointed workflow state. |

## Agents, tools and data

| Agent | Job | Tools and data (least privilege) | Checked in code |
| --- | --- | --- | --- |
| `intake` | Free-text request → `OnboardingRequest` | Model only | Not a request → stops with an example, no downstream calls |
| `contract_analyst` | Partner OpenAPI contract → operations, fields, rules, ambiguities | The `partner-contracts` Blob container only. The name is validated and the size capped, and the model never fetches URLs. | Coverage against the operation list parsed from the contract; one corrective retry |
| `erp_analyst` | Live Business Central schema for what the contract touches; real gaps only | Business Central MCP, 4 read-only schema tools (search, describe, find tables, table schema), through the `tb-erp-readonly` toolbox with the user's own OAuth token. Knowledge base (playbook) for gap checks. | Every field must be in the live `_availableFields`; invented fields are dropped |
| `integration_planner` | Field mappings, work packages, gaps with options, open questions | Knowledge base (standards). **No ERP access**: maps only onto the field list `erp_analyst` verified. | Unverified ERP fields cleared; citations kept only if retrieved; each operation in exactly one package |
| `engineer_escalation` | Pauses on blocking gaps; records the engineer's decision | None | Approve, stop, or a free-text decision stored in `PlanGap.decision` |
| `builder` ×3 *(stub)* | One work package → FastAPI route plus tests | Knowledge base (coding and testing standards); cannot push | Planned: schema adherence, planted-defect evals |
| `review_panel` *(stub)* | Bounded multi-reviewer group chat | Knowledge base (security checklist, standards) | Unanimous APPROVED, at most 3 rounds |
| `publisher` *(stub)* | Branch, commit, draft PR, board card | GitHub write (toolbox `tb-github-write`), the only writer besides `release` | |
| `test_monitor` *(stub)* | Waits for CI: pytest, schemathesis, gitleaks | GitHub Actions read | Planned: deviation → engineer escalation |
| `human_approval` | Merge approval with a grounded summary | None | Approve, or reject with notes |
| `release` *(stub)* | Merge, move the board card, notify | GitHub write | |

## How the information flows

1. **Request in.** A chat message goes to `intake`, which produces an `OnboardingRequest` (partner, contract file, goal).
2. **Parallel analysis.**
   - `contract_analyst` reads the contract from Blob and produces a `ContractSpec`.
   - `erp_analyst` reads the live Business Central schema over MCP and produces an `ErpContext`, with every field verified.
3. **Plan.** `integration_planner` combines both and retrieves CRONUS standards from the knowledge base. The result is a `BuildPlan`: mappings onto verified fields, work packages with cited standards, gaps, and open questions.
4. **Engineer gate.** If a gap is blocking, the turn ends with the question and the plan waits in checkpointed state. The engineer's next message goes back through `intake` to `engineer_escalation` (an `EngineerDecision`), and their decision is written into the plan.
5. **Build and review** *(stubs)*. The builders produce `CodeBatch`es, and the review panel turns them into a `PanelVerdict`.
6. **Ship** *(stubs)*. The publisher opens the PR (`PullRequestRef`), and `test_monitor` turns the CI results into a `TestReport`.
7. **Merge gate.** The workflow checkpoints again and shows a summary built from the real analysis, plan and decisions. The engineer approves, and `release` merges.

Workflow state that later steps need goes through checkpointed workflow state, so a paused run survives across turns, users and container restarts.

## Identity and access

| Identity | Can do | How |
| --- | --- | --- |
| Hosted agent (Entra agent identity) | Call the model, read the knowledge base index, read the `partner-contracts` container | Foundry User (project + account), Search Index Data Reader, Storage Blob Data Reader on one container (`scripts/grant-agent-roles.ps1`) |
| The signed-in user (through the toolbox) | Read the Business Central schema as themselves | OAuth identity passthrough. Foundry stores the token per user, and the agent never sees it. |
| Business Central MCP configuration `erp-analyst-readonly` | Read-only APIs only | Set in Business Central; the agent also allowlists 4 tools client-side |
| GitHub *(planned)* | Repo, PR and Project writes, for `publisher` and `release` only | Fine-grained PAT in toolbox `tb-github-write`, never in the container |

## Observability

- Foundry **Traces**: per-turn duration, input and output tokens, and estimated cost. Agent Framework spans go to Application Insights.
- Deterministic quality signals on every run: `BuildPlan.unverified_mappings`, `unverified_citations`, contract coverage, and the number of live MCP calls and knowledge-base queries (shown in the progress lines).
