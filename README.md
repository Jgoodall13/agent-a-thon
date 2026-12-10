# ERP Integrator

[![evals](https://github.com/Jgoodall13/agent-a-thon/actions/workflows/evals.yml/badge.svg)](https://github.com/Jgoodall13/agent-a-thon/actions/workflows/evals.yml)

A multi-agent workflow that onboards a new logistics (3PL) partner onto Microsoft Dynamics 365 Business Central. The partner's API contract goes in. Out comes reviewed, tested integration code in a GitHub pull request, tracked on a project board. An engineer decides anything the ERP can't support, and approves before anything merges.

By hand, this takes an integration engineer days. Hosted, the agent takes about nine minutes of its own time: 2 minutes to the engineer's question, then 6½ minutes from the engineer's decision to the merge card.

Built for the Microsoft Agent-a-thon, Level 3 Architect track. Python, [Microsoft Agent Framework](https://github.com/microsoft/agent-framework), deployed as a Microsoft Foundry hosted agent. **All data is fictional:** CRONUS USA, Inc. is Business Central's demo company, and Fabrikam Logistics, Contoso Freight and Tailspin Fulfillment are made-up partners.

![The ERP Integrator workflow: eleven nodes, four orchestration patterns, two human gates](docs/images/workflow.png)

## What it produces

The agent works in its own repo, [cronus-integrations](https://github.com/Jgoodall13/cronus-integrations). Each onboarding opens an issue, a branch and a draft pull request (27 files: a FastAPI adapter on CRONUS's reviewed template, about 45 tests, `integration.yaml` and a partner README). The repo's CI runs pytest and gitleaks, and a branch ruleset refuses to merge a red build.

- [PR #8](https://github.com/Jgoodall13/cronus-integrations/pull/8): green CI, approved by the engineer, merged.
- [PR #6](https://github.com/Jgoodall13/cronus-integrations/pull/6): red CI. The merge card recommended reject, and GitHub refused the merge.

## How it works

One Agent Framework workflow of eleven nodes, served by one Foundry hosted agent on the Responses protocol.

| Pattern | Where |
|---|---|
| Sequential | intake → planning → publishing → CI → release |
| Concurrent fan-out / fan-in | `contract_analyst` and `erp_analyst` run in parallel; three `builder`s take the work packages in parallel |
| Group chat | `review_panel`: security, standards and ERP reviewers and the author, in a `GroupChatBuilder`, up to 3 rounds, structured findings |
| Human in the loop | `engineer_escalation` (before building, for any blocking gap) and `human_approval` (the merge card) |

What makes it production-grade:

- **Least privilege per node.** Business Central goes through a read-only Foundry toolbox (`tb-erp-readonly`), GitHub through a separate write toolbox (`tb-github-write`). No credential sits in the container. Each node gets an allowlist of tools; the ERP analyst sees 4 of Business Central's 9 MCP tools.
- **No invented ERP fields.** The ERP analyst reads the live Business Central schema. A deterministic verifier drops any field the model produces that isn't in it, and gaps go to the engineer instead.
- **Grounded in company standards.** A Foundry IQ knowledge base (Azure AI Search) holds CRONUS's integration standards, security checklist, Business Central playbook, testing standards and onboarding runbook. Every citation is checked against what was really retrieved.
- **Code, not a model, acts on GitHub.** `publisher`, `test_monitor` and `release` are plain code. Release merges only the commit CI tested.
- **The agent never runs the code it writes.** CI does.
- **Structured outputs everywhere.** Every hop is a Pydantic model; loops are bounded.

## Where to look

| Path | What |
|---|---|
| [`pipeline/workflow.py`](src/agent-framework-workflows-responses/pipeline/workflow.py) | The graph, and the chat-friendly approval handling |
| [`pipeline/nodes.py`](src/agent-framework-workflows-responses/pipeline/nodes.py) | One executor per node: instructions, tools, structured output, verifiers |
| [`pipeline/review.py`](src/agent-framework-workflows-responses/pipeline/review.py) | The review panel (`GroupChatBuilder`) |
| [`pipeline/bc_mcp.py`](src/agent-framework-workflows-responses/pipeline/bc_mcp.py) | Business Central MCP: toolbox or local sign-in, tool allowlist, live field list |
| [`pipeline/knowledge.py`](src/agent-framework-workflows-responses/pipeline/knowledge.py) | Knowledge-base search with citation grounding |
| [`pipeline/github.py`](src/agent-framework-workflows-responses/pipeline/github.py) | GitHub through the toolbox, with a per-node tool and argument allowlist |
| [`pipeline/adapter.py`](src/agent-framework-workflows-responses/pipeline/adapter.py) | The adapter template and the static checks on generated code |
| [`pipeline/telemetry.py`](src/agent-framework-workflows-responses/pipeline/telemetry.py) | Business metrics on the per-node OpenTelemetry spans |
| [`main.py`](src/agent-framework-workflows-responses/main.py) | The hosted server |
| [`data/`](data/) | Partner contracts and the knowledge-base documents (fictional) |
| [`evals/`](evals/) | The three evaluation layers and their committed results |
| [`docs/observability.md`](docs/observability.md) | Traces, business metrics, KQL and what they've shown |
| [`docs/erp-integrator-plan.md`](docs/erp-integrator-plan.md) | The design plan |

## Evaluation

Three layers, from cheap and deterministic to model-judged. Details and results: [evals/README.md](evals/README.md).

1. **Deterministic gates in CI** on every push ([evals.yml](.github/workflows/evals.yml)). The static gate catches 7 of 7 planted mechanical defects, and the latest committed analysis run must meet every gate.
2. **Ground truth on three partners**, including a contract with a planted prompt injection. Every gate passes: full contract coverage, 0 invented ERP fields, 56 of 56 citations grounded, correct escalation on all three, injection ignored. The review panel blocks 4 of 4 planted logic defects.
3. **Foundry cloud evaluation**, with gpt-6.2-sol as the judge: relevance, coherence, intent resolution, violence and indirect attack pass on every item; groundedness, task adherence and tool call accuracy show what to improve next.

![Foundry evaluator results](docs/images/foundry-evaluators.png)

## Observability

Every hosted turn is one trace in Application Insights, with a span per node, model call and tool call, plus `erp_integrator.*` business attributes (gaps, review rounds, CI result, approval wait). The traces showed that the review panel uses 68% of a run's input tokens, which is the next optimisation. Details: [docs/observability.md](docs/observability.md).

![Input tokens per agent](docs/images/tokens-per-agent.png)

## Running it

It needs Azure resources that this repo doesn't create on its own: a Foundry project with a `gpt-6.2-sol` deployment, a Business Central environment with an MCP server configuration, the knowledge base on Azure AI Search, and the two Foundry toolboxes. The setup notes are in [docs/](docs/).

From the repo root:

```bash
azd ai agent run                                   # run locally on http://localhost:8088
azd ai agent invoke --local "$(cat data/partners/fabrikam-logistics/onboarding-request.md)"
azd deploy                                         # deploy to Foundry
```

The project began as Foundry's *Workflow agent (Responses, Agent Framework, Python)* template; the template's README is in this repo's history.

**Stack:** Python 3.13, agent-framework-core 1.26, agent-framework-orchestrations 1.4.2, agent-framework-foundry-hosting 1.0.0b261112, MCP 2.3, Microsoft Foundry hosted agents, Business Central API v2.0 over MCP, Azure AI Search (Foundry IQ), Application Insights, GitHub Actions.
