"""The deterministic eval gates. CI runs these on every push (.github/workflows/evals.yml): no model
calls, no Azure.

The model-driven evals (run_analysis.py + score.py, defects.py --panel, foundry_eval.py) run on
demand, because they cost tokens and need the live Business Central and knowledge base. Their
latest committed results are held to the same gates here, so a regression can't be committed quietly.
"""

import pytest

import defects
import score
from _harness import DATA, latest_run, load_cases
from pipeline.adapter import find_secrets
from pipeline.contracts import contract_operations

CASES = load_cases()


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_dataset_matches_its_contract(case):
    """The ground truth lists exactly the operations the contract defines."""
    [contract] = (DATA / case["id"]).glob("*.openapi.yaml")
    ops = [op for op, _, _ in contract_operations(contract.read_text(encoding="utf-8"))]
    assert sorted(ops) == sorted(case["operations"])


def test_static_gate_passes_reviewed_code_and_catches_every_mechanical_defect():
    report = defects.run_static()
    assert report["control_clean"], report["control_problems"]
    missed = [r["id"] for r in report["results"] if r["kind"] == "static" and not r["caught_by_static"]]
    assert not missed, f"static gate missed: {missed}"


@pytest.mark.parametrize("line", [
    'API_KEY = "fab_live_9f8e7d6c5b4a3f2e1d0c8b7a"',
    'FABRIKAM_API_KEY = "fab_live_9f8e7d6c5b4a3f2e1d0c8b7a"',  # hole 1, found by defects.py
    'headers = {"X-Fabrikam-Api-Key": "fab_live_9f8e7d6c5b4a3f2e1d0c8b7a"}',  # hole 2, found writing these tests
    'client_secret="Q8f~2mXr.Lk9Vz4pT7wN3bY6"',
    "-----BEGIN RSA PRIVATE KEY-----",
    "DefaultEndpointsProtocol=https;AccountName=x;AccountKey=bm90IGEgcmVhbCBrZXkgYXQgYWxs==",
])
def test_find_secrets_flags(line):
    assert find_secrets(line)


@pytest.mark.parametrize("line", [
    'API_KEY_HEADER = "X-Fabrikam-Api-Key"',  # names a header, holds no secret
    'PARTNER_API_KEYS_ENV = "PARTNER_API_KEYS"',  # names an env var
    'token_url = "https://login.microsoftonline.com/common/oauth2/v2.0/token"',
    'api_key = settings.partner_api_key',  # read from settings: the right way
    'headers = {"X-Fabrikam-Api-Key": "test-partner-key-123"}',  # test fixture value
])
def test_find_secrets_ignores(line):
    assert not find_secrets(line)


def test_latest_analysis_run_meets_the_gates():
    run = latest_run()
    if run is None:
        pytest.skip("no analysis run committed under evals/results/")
    scores = score.score_run(run)
    assert {s["case"] for s in scores} == {c["id"] for c in CASES}, "the run must cover every case"
    assert not score.gate_failures(scores)
