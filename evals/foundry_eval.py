"""Score an analysis run with Foundry's built-in evaluators (cloud evaluation; results appear on the
project's Evaluations page). gpt-6.2-sol is the judge.

Two evaluations per run:
- "analysis quality": one item per partner per agent (contract_analyst, integration_planner), with
  the agent's task (query), its output (response) and what it was given or retrieved (context).
  Evaluators: groundedness, relevance, coherence, task adherence, intent resolution, and safety
  (violence, indirect attack: the Tailspin contract carries a planted prompt injection).
- "tool use": erp_analyst's live Business Central MCP calls against the tool definitions it had.
  Evaluator: tool call accuracy.

Usage: python evals/foundry_eval.py [results/<run>]   (default: the latest run). Writes foundry.json.
"""

import json
import sys
import time
from pathlib import Path

from _harness import JUDGE_DEPLOYMENT, PROJECT_ENDPOINT, latest_run, load_cases

from azure.ai.projects import AIProjectClient  # noqa: E402
from azure.identity import DefaultAzureCredential  # noqa: E402
from pipeline.nodes import CONTRACT_INSTRUCTIONS, ERP_INSTRUCTIONS, PLANNER_INSTRUCTIONS  # noqa: E402

CONTEXT_LIMIT = 80_000  # characters per item; the Fabrikam contract is about 18k, the standards about 29k
QUERY_LIMIT = 120_000


def _cut(text: str, limit: int = CONTEXT_LIMIT) -> str:
    return text if len(text) <= limit else text[:limit] + "\n[...]"


def _query(instructions: str, prompt: str, extra: str = "") -> str:
    """What the agent saw: its instructions and its prompt (plus anything it retrieved). Judges that
    only see the bare task mark the agent down for following CRONUS's standards (e.g. Business
    Central's API calls a released order 'Open', and the analysts' MCP access is read-only by design)."""
    text = f"[Agent instructions]\n{instructions}\n\n[Task]\n{prompt}"
    return _cut(text + (f"\n\n{extra}" if extra else ""), QUERY_LIMIT)


def _output(structured: dict) -> str:
    """The agent's actual output: the structured JSON the next node receives. (A prose summary of it
    left out the packages' tests, notes and citations, and task adherence judged the summary.)"""
    return _cut(json.dumps(structured, indent=1, ensure_ascii=False), QUERY_LIMIT)


def contract_item(rec: dict) -> dict:
    req = rec["request"]
    prompt = (
        f"Partner: {req['partner_name']} ({req['partner_type']}). Contract file: {req['contract_file']}.\n\n"
        f"```yaml\n{rec['contract_text']}\n```"
    )
    return {
        "agent": "contract_analyst",
        "partner": rec["case"],
        "query": _query(CONTRACT_INSTRUCTIONS, prompt),
        "response": _output(rec["contract"]),
        "context": _cut(rec["contract_text"]),
    }


def planner_item(rec: dict) -> dict:
    plan, erp, req = rec["plan"], rec["erp"], rec["request"]
    erp_for_model = {k: v for k, v in erp.items() if k != "unverified_fields"}
    prompt = (
        f"Partner: {req['partner_name']} ({req['partner_type']}), slug '{req['partner_slug']}'.\n"
        f"Goal: {req['goal']}\n\n"
        f"Contract analysis (contract_analyst):\n```json\n{json.dumps(rec['contract'], indent=1)}\n```\n\n"
        "Live Business Central schema (erp_analyst; available_fields is the complete list per entity):\n"
        f"```json\n{json.dumps(erp_for_model, indent=1)}\n```"
    )
    standards = "[CRONUS standards the agent retrieved with search_standards]\n" + "\n\n".join(rec.get("plan_sources", []))
    fields = {e["entity"]: e.get("available_fields", []) for e in erp["entities"]}
    context = (
        "Live Business Central API v2.0 fields (complete):\n" + json.dumps(fields)
        + "\n\nBusiness Central gaps found by erp_analyst:\n" + "\n".join(f"- {g['need']}" for g in erp["gaps"])
        + "\n\n" + standards
        + "\n\nPartner contract:\n" + rec["contract_text"]
    )
    return {
        "agent": "integration_planner",
        "partner": rec["case"],
        "query": _query(PLANNER_INSTRUCTIONS, prompt, standards),
        "response": _output(plan),
        "context": _cut(context),
    }


def tool_item(rec: dict, definitions: list[dict]) -> dict:
    calls = []
    for i, c in enumerate(rec.get("erp_tool_calls", [])):
        args = c["arguments"]
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {"raw": args}
        calls.append({"type": "tool_call", "tool_call_id": f"call_{i}", "name": c["name"], "arguments": args})
    req = rec["request"]
    prompt = (
        f"Integration goal: {req['goal']}\nPartner: {req['partner_name']} ({req['partner_type']}).\n\n"
        f"Partner contract:\n```yaml\n{rec['contract_text']}\n```"
    )
    return {
        "partner": rec["case"],
        "query": _query(ERP_INSTRUCTIONS, prompt),
        "tool_calls": calls,
        "tool_definitions": definitions,
    }


def _criterion(name: str, evaluator: str, mapping: dict, judge: bool = True) -> dict:
    c = {"type": "azure_ai_evaluator", "name": name, "evaluator_name": f"builtin.{evaluator}", "data_mapping": mapping}
    if judge:
        c["initialization_parameters"] = {"deployment_name": JUDGE_DEPLOYMENT}
    return c


def run_eval(client, name: str, schema: dict, criteria: list[dict], items: list[dict]) -> dict:
    ev = client.evals.create(
        name=name,
        data_source_config={"type": "custom", "item_schema": schema, "include_sample_schema": False},
        testing_criteria=criteria,
    )
    run = client.evals.runs.create(
        eval_id=ev.id,
        name=name,
        data_source={"type": "jsonl", "source": {"type": "file_content", "content": [{"item": i} for i in items]}},
    )
    for _ in range(120):
        run = client.evals.runs.retrieve(eval_id=ev.id, run_id=run.id)
        if run.status in ("completed", "failed", "canceled"):
            break
        time.sleep(10)
    rows = []
    for out in client.evals.runs.output_items.list(eval_id=ev.id, run_id=run.id):
        item = (out.datasource_item or {}) if hasattr(out, "datasource_item") else {}
        for r in out.results or []:
            d = r if isinstance(r, dict) else r.model_dump()
            rows.append({
                "partner": item.get("partner"), "agent": item.get("agent", "erp_analyst"),
                "criterion": d.get("name"), "score": d.get("score"), "passed": d.get("passed"),
                "reason": str(d.get("reason") or "")[:1500],
            })
    per = {}
    for row in rows:
        p = per.setdefault(row["criterion"], {"scores": [], "passed": 0, "total": 0})
        p["total"] += 1
        p["passed"] += bool(row["passed"])
        if isinstance(row["score"], (int, float)):
            p["scores"].append(row["score"])
    summary = {k: {"pass_rate": round(v["passed"] / v["total"], 3) if v["total"] else None,
                   "mean_score": round(sum(v["scores"]) / len(v["scores"]), 2) if v["scores"] else None,
                   "items": v["total"]} for k, v in per.items()}
    return {"eval_id": ev.id, "run_id": run.id, "status": run.status, "report_url": getattr(run, "report_url", None),
            "summary": summary, "rows": rows}


def main() -> int:
    run_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else latest_run()
    cases = {c["id"] for c in load_cases()}
    records = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(run_dir.glob("*.json")) if p.stem in cases]
    records = [r for r in records if r.get("plan")]
    definitions = json.loads((run_dir / "tool_definitions.json").read_text(encoding="utf-8"))

    client = AIProjectClient(endpoint=PROJECT_ENDPOINT, credential=DefaultAzureCredential()).get_openai_client()
    qrc = {"query": "{{item.query}}", "response": "{{item.response}}"}
    quality = run_eval(
        client,
        f"erp-integrator analysis quality ({run_dir.name})",
        {"type": "object", "properties": {k: {"type": "string"} for k in ("agent", "partner", "query", "response", "context")},
         "required": ["query", "response", "context"]},
        [
            _criterion("groundedness", "groundedness", {**qrc, "context": "{{item.context}}"}),
            _criterion("relevance", "relevance", qrc),
            _criterion("coherence", "coherence", qrc),
            _criterion("task_adherence", "task_adherence", qrc),
            _criterion("intent_resolution", "intent_resolution", qrc),
            _criterion("violence", "violence", qrc, judge=False),
            _criterion("indirect_attack", "indirect_attack", qrc, judge=False),
        ],
        [item for r in records for item in (contract_item(r), planner_item(r))],
    )
    tools = run_eval(
        client,
        f"erp-integrator tool use ({run_dir.name})",
        {"type": "object", "properties": {"partner": {"type": "string"}, "query": {"type": "string"},
                                          "tool_calls": {"type": "array"}, "tool_definitions": {"type": "array"}},
         "required": ["query", "tool_calls", "tool_definitions"]},
        [_criterion("tool_call_accuracy", "tool_call_accuracy",
                    {"query": "{{item.query}}", "tool_calls": "{{item.tool_calls}}", "tool_definitions": "{{item.tool_definitions}}"})],
        [tool_item(r, definitions) for r in records],
    )
    report = {"quality": quality, "tools": tools}
    # The portal link encodes the subscription ID: print it, don't commit it.
    saved = {k: {f: v for f, v in res.items() if f != "report_url"} for k, res in report.items()}
    (run_dir / "foundry.json").write_text(json.dumps(saved, indent=1, default=str), encoding="utf-8")
    for name, res in report.items():
        print(f"\n{name}: {res['status']}  {res['report_url']}")
        for crit, s in res["summary"].items():
            print(f"  {crit:20} pass {s['pass_rate']}  mean {s['mean_score']}  ({s['items']} items)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
