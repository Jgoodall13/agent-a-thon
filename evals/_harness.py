"""Shared helpers for the eval scripts: import path, dataset, a minimal WorkflowContext."""

import os
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
AGENT_SRC = ROOT / "src" / "agent-framework-workflows-responses"
EVALS = ROOT / "evals"
RESULTS = EVALS / "results"
DATA = ROOT / "data" / "partners"

if str(AGENT_SRC) not in sys.path:
    sys.path.insert(0, str(AGENT_SRC))

# The same values azd gives the agent locally (azure.yaml); public, not secrets.
PROJECT_ENDPOINT = "https://aif-agent-a-thon.services.ai.azure.com/api/projects/proj-agent-a-thon"
JUDGE_DEPLOYMENT = "gpt-6.2-sol"
os.environ.setdefault("FOUNDRY_PROJECT_ENDPOINT", PROJECT_ENDPOINT)
os.environ.setdefault("AZURE_AI_MODEL_DEPLOYMENT_NAME", JUDGE_DEPLOYMENT)


def load_cases() -> list[dict]:
    return yaml.safe_load((EVALS / "dataset" / "cases.yaml").read_text(encoding="utf-8"))["cases"]


def latest_run() -> Path | None:
    runs = sorted(p for p in RESULTS.glob("*") if p.is_dir()) if RESULTS.exists() else []
    return runs[-1] if runs else None


class EvalContext:
    """Just enough of WorkflowContext to drive one node: shared state, captured outputs and messages."""

    def __init__(self, state: dict, outputs: list[str]) -> None:
        self.state = state
        self.outputs = outputs
        self.sent: list = []

    def get_state(self, key):
        return self.state.get(key)

    def set_state(self, key, value) -> None:
        self.state[key] = value

    async def yield_output(self, text) -> None:
        self.outputs.append(str(text))

    async def send_message(self, message) -> None:
        self.sent.append(message)
