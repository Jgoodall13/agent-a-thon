# Observability

## What is collected

Hosted, the Foundry agent server exports OpenTelemetry to the project's Application Insights (`aif-agent-a-thon-appinsights`). Agent Framework instruments the workflow out of the box, so no tracing code was needed for the spans. One trace per turn:

| Span (App Insights `dependencies`) | One per | Carries |
|---|---|---|
| `invoke_workflow` | turn | the whole turn's duration |
| `executor.process <node>` | node run (`intake`, `contract_analyst`, ..., `release`) | node duration, success; **plus our `erp_integrator.*` business attributes** (below) |
| `invoke_agent <agent>` | LLM agent run (including each review panel participant) | input/output/reasoning tokens, the agent's instructions and messages |
| `chat gpt-6.2-sol` | model call | tokens, finish reason, response id |
| `execute_tool <tool>` / `tools/call <tool>` | tool call (Business Central MCP, `search_standards`, GitHub) | duration, success |
| `POST .../toolboxes/<toolbox>/...` | toolbox HTTP call | which permission tier was used (`tb-erp-readonly`, `tb-github-write`) |
| `edge_group.process`, `message.send` | hop between nodes | fan-out/fan-in structure |

**Business attributes** (`pipeline/telemetry.py`, `record()` in each node; `customDimensions["erp_integrator.*"]`):

| Node | Attributes |
|---|---|
| contract_analyst | `partner`, `operations_expected`, `operations_missed`, `ambiguities` |
| erp_analyst | `bc_tool_calls`, `playbook_searches`, `erp_gaps`, `invented_fields_dropped` |
| integration_planner | `mappings`, `mapped_to_erp`, `blocking_gaps`, `escalated`, `unverified_mappings_cleared`, `ungrounded_citations_dropped`, `kb_queries` |
| engineer_escalation | `engineer_decision` (approve / own decision / stop) |
| builder_N | `packages`, `files`, `tests`, `static_problems` |
| review_panel | `verdict`, `review_rounds`, `static_problems_after_review` |
| publisher | `pull_request`, `files` |
| test_monitor | `ci_status`, `ci_seconds`, `ci_failed_checks`, `deviations` |
| human_approval | `merge_approved`, `approval_wait_s` |
| release | `merged`, `merge_refused` (e.g. the ruleset refusing a red build) |

## Queries (App Insights → Logs)

Latency per node (where the time goes):

```kusto
dependencies
| where name startswith "executor.process"
| extend node = tostring(customDimensions["executor.id"])
| summarize runs = count(), p50_s = round(percentile(duration, 50) / 1000, 1),
            p95_s = round(percentile(duration, 95) / 1000, 1), failed = countif(success == false) by node
| order by p95_s desc
```

Tokens per agent (where the cost goes):

```kusto
dependencies
| where name startswith "invoke_agent "
| extend agent = substring(name, 13),
         tin = toint(customDimensions["gen_ai.usage.input_tokens"]),
         tout = toint(customDimensions["gen_ai.usage.output_tokens"])
| summarize calls = count(), input_tokens = sum(tin), output_tokens = sum(tout) by agent
| order by input_tokens desc
```

Tool calls: volume, failures, slowest:

```kusto
dependencies
| where name startswith "execute_tool " or name startswith "tools/call "
| summarize calls = count(), failed = countif(success == false), p95_ms = round(percentile(duration, 95)) by name
| order by p95_ms desc
```

Escalation rate, review rounds, CI pass rate, approval wait (the business attributes):

```kusto
dependencies
| where name startswith "executor.process"
| extend node = tostring(customDimensions["executor.id"]), d = customDimensions
| summarize
    onboardings     = countif(node == "integration_planner"),
    escalation_rate = round(avg(iif(node == "integration_planner", toint(tobool(d["erp_integrator.escalated"])), int(null))), 2),
    avg_review_rounds = round(avg(iif(node == "review_panel", toint(d["erp_integrator.review_rounds"]), int(null))), 1),
    panel_approved  = countif(node == "review_panel" and tostring(d["erp_integrator.verdict"]) == "APPROVED"),
    ci_first_try_pass_rate = round(avg(iif(node == "test_monitor", toint(tostring(d["erp_integrator.ci_status"]) == "passed"), int(null))), 2),
    invented_fields_dropped = sum(iif(node == "erp_analyst", toint(d["erp_integrator.invented_fields_dropped"]), 0)),
    median_approval_wait_min = round(percentile(iif(node == "human_approval", toint(d["erp_integrator.approval_wait_s"]), int(null)), 50) / 60.0, 1)
```

(There's no CI fix loop, so every CI run is a first try.)

## What it has told us so far (hosted runs, versions 3 to 9)

- **The review panel is most of the cost.** Over the two full runs on the current graph (versions 7 and 8), a run used about 680k input and 67k output tokens. The three reviewers and the author account for 68% of the input: each reviewer reads the whole code, contract, live field list and standards in every round, about 130k input tokens per reviewer per run. Most of it is a cached prefix: in one reviewer call, 29.5k of 30k input tokens were cache writes. Next lever: give each reviewer only the files in its area, or only the changed files after round 1.
- **`erp_analyst` is the most expensive analysis agent** (about 61k input tokens per run). Business Central's action descriptions are large tool results the model re-reads. Next lever: cache `bc_actions_describe` per entity, or describe only the entities the playbook names.
- **`bc_actions_search` is the slowest tool** (p95 22 s, against about 4 s for `describe`). The playbook already names the entities, so the search can be skipped for known ones.
- **The review panel is the slowest node** (p95 about 214 s): 3 reviewers plus the author, for up to 3 rounds. Rounds and verdicts per run are now attributes, so we can see whether the blocking bar in the reviewer prompts actually converges.
- **Tool failures are rare and visible.** 1 failed `bc_actions_describe` in 57 calls: the intermittent Business Central connection that `bc_mcp.py` retries.

## How it's used to improve the agent

1. **Diagnose a run.** Open the turn's trace (the Foundry portal's agent Traces tab, or App Insights → Transaction search). Each node is a span, and each agent's instructions, messages and tool calls are visible. A wrong plan is traced to the tool result or retrieved standard that caused it.
2. **Spot regressions.** Node p95 latency, tokens per agent and the escalation rate are compared before and after each deploy (the `gen_ai.agent.version` dimension).
3. **Feed the evals.** An escalated or rejected production run becomes a new case in `evals/dataset/cases.yaml` (see `evals/README.md`). Message content is captured, so the case can be rebuilt from the trace.
4. **Governance.** Every model call and tool call is attributable to the agent's own Entra identity and to the toolbox, so which permission tier it used is on record. Message content capture is on in this deployment (all data is fictional). With real partner data, turn content capture off or restrict who can read the App Insights workspace.
