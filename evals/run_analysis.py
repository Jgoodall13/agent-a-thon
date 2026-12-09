"""Run the analysis half of the workflow on every eval partner and save the results.

    intake -> contract_analyst || erp_analyst -> integration_planner

Real nodes, real model, live Business Central (read-only MCP) and the live knowledge base, driven
node by node, so no partner ever reaches the builders or GitHub. One JSON per partner goes to
evals/results/<run>/, with what score.py and foundry_eval.py need: the request, every node's
structured output, erp_analyst's tool calls, the standards the planner retrieved, and timings.

Usage (from the repo root, with the agent's venv):
    src/agent-framework-workflows-responses/.venv/Scripts/python evals/run_analysis.py [case-id ...]
"""

import asyncio
import json
import sys
import time
from datetime import datetime, timezone

from _harness import DATA, RESULTS, EvalContext, load_cases  # noqa: I001  (sets sys.path)

from agent_framework import Content, Message  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

load_dotenv(RESULTS.parents[1] / ".env")

from pipeline import nodes  # noqa: E402
from pipeline.bc_mcp import ALLOWED_TOOLS, business_central_tool, remote_name  # noqa: E402
from pipeline.contracts import fetch_contract  # noqa: E402
from pipeline.knowledge import knowledge_base  # noqa: E402
from pipeline.models import ContractSpec, ErpContext  # noqa: E402


def _dump(value):
    return value.model_dump(mode="json") if hasattr(value, "model_dump") else value


async def run_case(case: dict) -> dict:
    slug = case["id"]
    text = (DATA / slug / "onboarding-request.md").read_text(encoding="utf-8")
    state: dict = {}
    outputs: list[str] = []
    record: dict = {"case": slug, "seconds": {}, "outputs": outputs}
    started = time.monotonic()

    ctx = EvalContext(state, outputs)
    await nodes.Intake("intake").from_chat([Message(role="user", contents=[Content.from_text(text)])], ctx)
    record["seconds"]["intake"] = round(time.monotonic() - started, 1)
    if not ctx.sent:
        record["stopped"] = "intake"
        return record
    request = ctx.sent[-1]
    record["request"] = _dump(request)
    record["contract_text"] = await fetch_contract(request.partner_slug, request.contract_file)

    t = time.monotonic()
    c_ctx, e_ctx = EvalContext(state, outputs), EvalContext(state, outputs)
    await asyncio.gather(
        nodes.ContractAnalyst("contract_analyst").analyse(request, c_ctx),
        nodes.ErpAnalyst("erp_analyst").analyse(request, e_ctx),
    )
    record["seconds"]["analysts"] = round(time.monotonic() - t, 1)
    contract = next((m for m in c_ctx.sent if isinstance(m, ContractSpec)), None)
    erp = next((m for m in e_ctx.sent if isinstance(m, ErpContext)), None)
    record["contract"], record["erp"] = _dump(contract), _dump(erp)
    record["erp_tool_calls"] = state.get(nodes.STATE_ERP_TOOL_CALLS, [])
    if contract is None or erp is None:
        record["stopped"] = "contract_analyst" if contract is None else "erp_analyst"
        return record

    t = time.monotonic()
    p_ctx = EvalContext(state, outputs)
    await nodes.IntegrationPlanner("integration_planner").plan([contract, erp], p_ctx)
    record["seconds"]["planner"] = round(time.monotonic() - t, 1)
    record["plan"] = _dump(p_ctx.sent[-1]) if p_ctx.sent else None
    record["plan_sources"] = state.get(nodes.STATE_PLAN_SOURCES, [])
    record["seconds"]["total"] = round(time.monotonic() - started, 1)
    if record["plan"] is None:
        record["stopped"] = "integration_planner"
    return record


async def tool_definitions() -> list[dict]:
    """The tools erp_analyst is given (Business Central allowlist + search_standards), for tool-call evals."""
    defs = []
    async with business_central_tool() as bc, knowledge_base() as kb:
        wanted = {remote_name(bc, t) for t in ALLOWED_TOOLS}
        for f in [*bc.functions, kb.search_tool(max_calls=3)]:
            if f.name in wanted or f.name == "search_standards":
                params = f.parameters() if callable(getattr(f, "parameters", None)) else getattr(f, "parameters", {})
                defs.append({"name": f.name, "description": f.description or "", "parameters": params or {}})
    return defs


async def main(selected: list[str]) -> None:
    cases = [c for c in load_cases() if not selected or c["id"] in selected]
    out = RESULTS / datetime.now(timezone.utc).strftime("%Y%m%d-%H%M")
    out.mkdir(parents=True, exist_ok=True)
    print(f"run {out.name}: {', '.join(c['id'] for c in cases)}")
    records = await asyncio.gather(*(run_case(c) for c in cases), return_exceptions=True)
    for case, record in zip(cases, records):
        if isinstance(record, BaseException):
            record = {"case": case["id"], "stopped": f"{type(record).__name__}: {record}"}
        (out / f"{case['id']}.json").write_text(json.dumps(record, indent=1, default=str), encoding="utf-8")
        print(f"  {case['id']}: {record.get('stopped') or 'ok'} {record.get('seconds', {})}")
    (out / "tool_definitions.json").write_text(json.dumps(await tool_definitions(), indent=1), encoding="utf-8")
    print(f"saved to {out}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
