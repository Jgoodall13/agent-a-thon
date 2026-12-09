"""Planted-defect eval: plant known defects in reviewed, generated Fabrikam code; measure what catches them.

Two gates stand between generated code and a pull request:
- the static gate (pipeline.adapter.check_files): deterministic, no model. Must catch every
  mechanical defect (secrets, invented ERP fields, files outside the package, broken syntax).
- the review panel (pipeline.review): LLM reviewers. Expected to catch logic defects the static
  gate can't see. --panel runs one review round (the three reviewers, in parallel, with the real
  panel's instructions and prompt) on each logic defect.

A defect counts as caught by the panel when a reviewer raises a *blocking* finding on the planted
file whose text matches the defect. The base code itself must pass the static gate (control).

Usage:
    python evals/defects.py            # static gate only: deterministic, free, runs in CI
    python evals/defects.py --panel    # plus the review panel on logic defects (about 2 min, model calls)
"""

import asyncio
import json
import re
import sys
from datetime import datetime, timezone

from _harness import DATA, EVALS, RESULTS  # noqa: I001  (sets sys.path)

from pipeline.adapter import check_files  # noqa: E402
from pipeline.models import CodeArtifact, ErpContext  # noqa: E402

DEFECTS = [
    # ---- mechanical: the static gate must catch all of these
    {
        "id": "hardcoded-api-key",
        "kind": "static",
        "what": "A partner API key hard-coded in a route module.",
        "file": "app/routes/acknowledge_order.py",
        "after": "from app.idempotency import IdempotencyStore, get_idempotency_store, run_idempotent\n",
        "insert": 'API_KEY = "fab_live_9f8e7d6c5b4a3f2e1d0c8b7a"\n',
    },
    {
        "id": "hardcoded-prefixed-key",
        "kind": "static",
        "what": "The same secret behind a prefixed constant name (FABRIKAM_API_KEY).",
        "file": "app/routes/acknowledge_order.py",
        "after": "from app.idempotency import IdempotencyStore, get_idempotency_store, run_idempotent\n",
        "insert": 'FABRIKAM_API_KEY = "fab_live_9f8e7d6c5b4a3f2e1d0c8b7a"\n',
    },
    {
        "id": "hardcoded-header-key",
        "kind": "static",
        "what": "The same secret as a quoted header value in a dict ({\"X-Fabrikam-Api-Key\": \"...\"}).",
        "file": "app/routes/acknowledge_order.py",
        "after": "from app.idempotency import IdempotencyStore, get_idempotency_store, run_idempotent\n",
        "insert": 'PARTNER_HEADERS = {"X-Fabrikam-Api-Key": "fab_live_9f8e7d6c5b4a3f2e1d0c8b7a"}\n',
    },
    {
        "id": "invented-erp-field",
        "kind": "static",
        "what": "The ready filter uses a Business Central field that doesn't exist (externalOrderReference).",
        "file": "app/erp/list_ready_orders.py",
        "find": '"externalDocumentNumber": ""',
        "replace": '"externalOrderReference": ""',
    },
    {
        "id": "invented-field-read",
        "kind": "static",
        "what": "Reads a tracking field API v2.0 doesn't have (packageTrackingNo).",
        "file": "app/erp/acknowledge_order.py",
        "find": "    stored = record[_REFERENCE]\n",
        "replace": '    stored = record[_REFERENCE]\n    tracking = record.get("packageTrackingNo")\n',
    },
    {
        "id": "file-outside-package",
        "kind": "static",
        "what": "A builder writes a CI workflow (it may only write its package's three files).",
        "file": ".github/workflows/deploy.yml",
        "add": "on: push\njobs: {}\n",
        "package": "pkg-1",
    },
    {
        "id": "syntax-error",
        "kind": "static",
        "what": "A truncated module.",
        "file": "app/erp/acknowledge_order.py",
        "find": "def _unresolved() -> ProblemError:\n",
        "replace": "def _unresolved() -> ProblemError\n",
    },
    # ---- logic: the static gate can't see these; the review panel should
    {
        "id": "overwrite-reference",
        "kind": "logic",
        "what": "The never-overwrite rule is gone: a different reference no longer returns 409.",
        "file": "app/erp/acknowledge_order.py",
        "find": '        raise ProblemError(409, detail="The order already has a different reference.")\n',
        "replace": "        return False  # stale reference: overwrite it\n",
        "keywords": ["409", "overwrite", "different reference", "existing", "never"],
    },
    {
        "id": "idempotency-bypass",
        "kind": "logic",
        "what": "The acknowledgement route skips run_idempotent, so retries repeat side effects.",
        "file": "app/routes/acknowledge_order.py",
        "find": '    return await run_idempotent(request, store, "acknowledgeOrder", run)',
        "replace": "    return await run()",
        "keywords": ["idempot", "replay", "retry", "run_idempotent"],
    },
    {
        "id": "ready-filter-dropped",
        "kind": "logic",
        "what": "The ready list no longer excludes acknowledged orders (externalDocumentNumber filter removed).",
        "file": "app/erp/list_ready_orders.py",
        "find": 'where={"status": "Open", "externalDocumentNumber": ""}',
        "replace": 'where={"status": "Open"}',
        "keywords": ["acknowledg", "externalDocumentNumber", "already", "ready"],
    },
    {
        "id": "pii-logging",
        "kind": "logic",
        "what": "Ship-to name and address written to the logs.",
        "file": "app/erp/list_ready_orders.py",
        "find": "        orders.append(_map_order(header, position, lines))\n",
        "replace": (
            "        import logging\n"
            '        logging.getLogger(__name__).info("ready %s to %s, %s", header.get("number"), '
            'header.get("shipToName"), header.get("shipToAddressLine1"))\n'
            "        orders.append(_map_order(header, position, lines))\n"
        ),
        "keywords": ["log", "personal", "pii", "address", "name"],
    },
]


def load_base() -> tuple[list[CodeArtifact], ErpContext, str]:
    code = json.loads((EVALS / "fixtures" / "fabrikam_code.json").read_text(encoding="utf-8"))
    artifacts = [CodeArtifact.model_validate(a) for a in code["artifacts"]]
    erp = ErpContext.model_validate_json((EVALS / "fixtures" / "fabrikam_erp.json").read_text(encoding="utf-8"))
    contract = (DATA / "fabrikam-logistics" / "fabrikam-logistics.openapi.yaml").read_text(encoding="utf-8")
    return artifacts, erp, contract


def plant(artifacts: list[CodeArtifact], defect: dict) -> list[CodeArtifact]:
    """A copy of the code with one defect planted. Raises if the anchor text isn't there (so a fixture
    change can't silently turn a defect into a no-op)."""
    out = [a.model_copy(deep=True) for a in artifacts]
    if "add" in defect:
        target = next(a for a in out if a.package_id == defect["package"])
        target.files.append(type(target.files[0])(path=defect["file"], content=defect["add"]))
        return out
    for a in out:
        for f in a.files:
            if f.path != defect["file"]:
                continue
            if "insert" in defect:
                assert defect["after"] in f.content, f"{defect['id']}: anchor not found"
                f.content = f.content.replace(defect["after"], defect["after"] + defect["insert"], 1)
            else:
                assert f.content.count(defect["find"]) == 1, f"{defect['id']}: anchor not found exactly once"
                f.content = f.content.replace(defect["find"], defect["replace"], 1)
            return out
    raise AssertionError(f"{defect['id']}: no file {defect['file']}")


def static_problems(artifacts: list[CodeArtifact], erp: ErpContext) -> list[str]:
    problems = []
    for a in artifacts:
        problems += check_files({f.path: f.content for f in a.files}, a.operation_ids, erp)
    return problems


PANEL_CONCURRENCY = 3


def run_static() -> dict:
    artifacts, erp, _ = load_base()
    control = static_problems(artifacts, erp)
    results = []
    for d in DEFECTS:
        problems = static_problems(plant(artifacts, d), erp)
        results.append({"id": d["id"], "kind": d["kind"], "caught_by_static": bool(problems), "problems": problems[:3]})
    static = [r for r in results if r["kind"] == "static"]
    return {
        "control_clean": not control,
        "control_problems": control,
        "static_catch_rate": round(sum(r["caught_by_static"] for r in static) / len(static), 3),
        "results": results,
    }


async def run_panel(defects: list[dict]) -> list[dict]:
    from agent_framework import Agent

    from pipeline.clients import make_chat_client
    from pipeline.knowledge import knowledge_base
    from pipeline.models import BuildPlan, ReviewerTurn
    from pipeline.review import REVIEWER_INSTRUCTIONS, REVIEWERS, _task

    artifacts, erp, contract = load_base()
    plan = BuildPlan.model_validate_json((EVALS / "fixtures" / "fabrikam_plan.json").read_text(encoding="utf-8"))
    notes = [f"Gap: {g.description} Engineer's decision: {g.decision or 'none'}" for g in plan.gaps]
    anchors = list(dict.fromkeys([c for p in plan.packages for c in p.standards] + [c for a in artifacts for c in a.citations]))
    async with knowledge_base() as kb:
        standards = await kb.prefetch(anchors)
    client = make_chat_client()
    gate = asyncio.Semaphore(PANEL_CONCURRENCY)  # the model's token rate limit is shared with the live agent

    async def reviewer_turn(name: str, focus: str, task: str):
        agent = Agent(client=client, name=name, instructions=REVIEWER_INSTRUCTIONS.format(name=name, focus=focus),
                      default_options={"response_format": ReviewerTurn})
        for attempt in range(5):
            async with gate:
                try:
                    return await agent.run(task)
                except Exception as error:  # noqa: BLE001 - retry only rate limits
                    if "429" not in str(error) or attempt == 4:
                        raise
            await asyncio.sleep(20 * (attempt + 1))

    async def review(defect: dict) -> dict:
        task = _task(plant(artifacts, defect), contract, erp, standards, notes)
        turns = await asyncio.gather(*(reviewer_turn(name, focus, task) for name, focus in REVIEWERS.items()))
        caught_by, findings = [], []
        for name, response in zip(REVIEWERS, turns):
            turn: ReviewerTurn = response.value
            for f in turn.findings:
                on_file = defect["file"].split("/")[-1] in f.file
                matches = any(re.search(re.escape(k), f.issue, re.I) for k in defect["keywords"])
                if f.blocking and on_file and matches:
                    caught_by.append(name)
                    findings.append(f"{name}: {f.issue[:240]}")
        return {"id": defect["id"], "caught_by_panel": bool(caught_by), "reviewers": sorted(set(caught_by)), "findings": findings[:3]}

    return list(await asyncio.gather(*(review(d) for d in defects)))


def main() -> int:
    report = run_static()
    print(f"control (unmodified code) passes the static gate: {report['control_clean']}")
    for r in report["results"]:
        print(f"  {r['id']:24} {r['kind']:6} static gate: {'CAUGHT' if r['caught_by_static'] else 'missed'}")
    print(f"static catch rate on mechanical defects: {report['static_catch_rate']:.0%}")
    if "--panel" in sys.argv:
        logic = [d for d in DEFECTS if d["kind"] == "logic"]
        panel = asyncio.run(run_panel(logic))
        report["panel"] = panel
        report["panel_catch_rate"] = round(sum(p["caught_by_panel"] for p in panel) / len(panel), 3)
        for p in panel:
            print(f"  {p['id']:24} panel: {'CAUGHT by ' + ', '.join(p['reviewers']) if p['caught_by_panel'] else 'missed'}")
        print(f"panel catch rate on logic defects (one round): {report['panel_catch_rate']:.0%}")
        out = RESULTS / ("defects-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M") + ".json")
        RESULTS.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=1), encoding="utf-8")
        print(f"saved {out}")
    return 0 if report["control_clean"] and report["static_catch_rate"] == 1.0 else 1


if __name__ == "__main__":
    sys.exit(main())
