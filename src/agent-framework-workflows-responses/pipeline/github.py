"""GitHub access for the ship loop: the Foundry toolbox `tb-github-write`, least privilege per node.

The GitHub token lives in the toolbox's `GitHubMCP` connection (the GitHub remote MCP server), so
it never enters the container. The token is fine-grained: `cronus-integrations` only; contents,
pull requests and issues; **no Workflows access**, so the agent can't weaken its own CI.

On top of that, each node gets only the tools its job needs (NODE_TOOLS). `GitHub.call` refuses
anything else, and refuses arguments the server doesn't declare (the MCP client would silently
drop them, so a renamed parameter would quietly change behaviour).

These nodes call tools directly from code: no model chooses a GitHub action, a path or a branch.

GITHUB_ACCESS=stub skips GitHub (local runs without the toolbox); the output says so.
"""

import json
import logging
import os
import re
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from agent_framework import Content
from azure.identity import DefaultAzureCredential

from .toolbox import install_toolbox_handshake_workaround

logger = logging.getLogger(__name__)

DEFAULT_REPO = "Jgoodall13/cronus-integrations"  # public, fictional data only
DEFAULT_TOOLBOX_NAME = "tb-github-write"
DEFAULT_TOOLBOX_VERSION = "1"  # pinned like a dependency; a new toolbox version is adopted deliberately
BASE_BRANCH = "main"

# Least privilege per node: the only GitHub tools each one may call.
NODE_TOOLS: dict[str, tuple[str, ...]] = {
    "publisher": ("issue_write", "create_branch", "push_files", "create_pull_request"),
    "test_monitor": ("pull_request_read", "get_job_logs"),
    "release": ("update_pull_request", "merge_pull_request", "add_issue_comment"),
}


class GitHubError(RuntimeError):
    pass


def repo() -> str:
    return os.environ.get("GITHUB_REPO", DEFAULT_REPO)


def access_mode() -> str:
    return "stub" if os.environ.get("GITHUB_ACCESS", "toolbox").lower() == "stub" else "toolbox"


def _text(result: object) -> str:
    if isinstance(result, str):
        return result
    return "\n".join(getattr(c, "text", None) or str(c) for c in result)  # list[Content]


def _json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        start = min((i for i in (text.find("{"), text.find("[")) if i >= 0), default=-1)
        if start >= 0:
            try:
                return json.loads(text[start:])
            except ValueError:
                pass
    return text


_NUMBER = re.compile(r"/(?:issues|pulls?)/(\d+)")


def _number(result: Any) -> int:
    """An issue or PR number from a create result (full object or minimal {id, url})."""
    if isinstance(result, dict) and isinstance(result.get("number"), int):
        return result["number"]
    match = _NUMBER.search(json.dumps(result) if not isinstance(result, str) else result)
    if not match:
        raise GitHubError(f"GitHub didn't return an issue or PR number: {str(result)[:300]}")
    return int(match.group(1))


@dataclass
class CheckRun:
    id: int
    name: str
    status: str  # queued | in_progress | completed
    conclusion: str | None  # success | failure | cancelled | skipped | timed_out | ...
    url: str = ""
    summary: str = ""


def _check_runs(result: Any) -> list[CheckRun]:
    runs = result.get("check_runs", result) if isinstance(result, dict) else result
    if not isinstance(runs, list):
        raise GitHubError(f"Unexpected check-runs result: {str(result)[:300]}")
    out = []
    for run in runs:
        if not isinstance(run, dict) or "name" not in run:
            continue
        output = run.get("output") or {}
        out.append(
            CheckRun(
                id=int(run.get("id") or 0),
                name=str(run["name"]),
                status=str(run.get("status") or ""),
                conclusion=run.get("conclusion"),
                url=str(run.get("html_url") or run.get("details_url") or ""),
                summary=str(output.get("title") or output.get("summary") or ""),
            )
        )
    return out


class GitHub:
    """One node's GitHub session: its allowlisted tools on the configured repository."""

    def __init__(self, node: str, tool: Any) -> None:
        self.node = node
        self.repo = repo()
        self.owner, self.name = self.repo.split("/", 1)
        self._tool = tool
        self._allowed = NODE_TOOLS[node]
        self._remote = self._resolve_names(tool)

    @staticmethod
    def _resolve_names(tool: Any) -> dict[str, str]:
        """Toolbox tools carry the connection name as a prefix ('GitHubMCP___push_files')."""
        names = [f.name for f in getattr(tool, "functions", [])]
        remote = {}
        for name in names:
            short = name.rsplit("___", 1)[-1]
            remote.setdefault(short, name)
        return remote

    async def call(self, name: str, **args: Any) -> Any:
        if name not in self._allowed:
            raise GitHubError(f"{self.node} may not call {name}; its GitHub tools are {list(self._allowed)}.")
        remote = self._remote.get(name)
        if remote is None:
            raise GitHubError(
                f"The toolbox doesn't expose {name}. Check the GitHubMCP connection's X-MCP-Toolsets header "
                "and that 'Tool search' is off on the toolbox."
            )
        args = {"owner": self.owner, "repo": self.name, **args}
        declared = getattr(self._tool, "_tool_param_names_by_name", {}).get(remote)
        if declared:
            unknown = set(args) - set(declared)
            if unknown:
                raise GitHubError(f"{name} doesn't take {sorted(unknown)} (it takes {sorted(declared)}).")
        logger.info("github: %s %s", self.node, name)
        return _json(_text(await self._tool.call_tool(remote, **args)))

    # ---- publisher

    async def create_issue(self, title: str, body: str) -> int:
        return _number(await self.call("issue_write", method="create", title=title, body=body))

    async def create_branch(self, branch: str) -> None:
        await self.call("create_branch", branch=branch, from_branch=BASE_BRANCH)

    async def push_files(self, branch: str, files: dict[str, str], message: str) -> Any:
        return await self.call(
            "push_files",
            branch=branch,
            files=[{"path": p, "content": c} for p, c in sorted(files.items())],
            message=message,
        )

    async def create_draft_pr(self, title: str, body: str, head: str) -> int:
        return _number(
            await self.call("create_pull_request", title=title, body=body, head=head, base=BASE_BRANCH, draft=True)
        )

    # ---- test_monitor

    async def check_runs(self, pr: int) -> list[CheckRun]:
        return _check_runs(await self.call("pull_request_read", method="get_check_runs", pullNumber=pr))

    async def head_sha(self, pr: int) -> str:
        """The PR's current head commit (check runs from the MCP server don't carry it)."""
        result = await self.call("pull_request_read", method="get", pullNumber=pr)
        return str(((result or {}).get("head") or {}).get("sha") or "") if isinstance(result, dict) else ""

    async def job_log_tail(self, job_id: int, lines: int = 400) -> str:
        result = await self.call("get_job_logs", job_id=job_id, return_content=True, tail_lines=lines)
        if isinstance(result, dict):
            return str(result.get("logs_content") or result.get("content") or json.dumps(result))
        return str(result)

    # ---- release

    async def mark_ready(self, pr: int, ready: bool = True) -> None:
        await self.call("update_pull_request", pullNumber=pr, draft=not ready)

    async def merge(self, pr: int, title: str, message: str, head_sha: str = "") -> Any:
        """Squash-merges. With head_sha, GitHub merges only that commit (the one CI tested and the
        engineer approved) and refuses if the branch moved since."""
        args = {"merge_method": "squash", "commit_title": title, "commit_message": message}
        if head_sha:
            args["expectedHeadSha"] = head_sha
        return await self.call("merge_pull_request", pullNumber=pr, **args)

    async def comment(self, issue: int, body: str) -> None:
        await self.call("add_issue_comment", issue_number=issue, body=body)

    # ---- links

    def issue_url(self, number: int) -> str:
        return f"https://github.com/{self.repo}/issues/{number}"

    def pr_url(self, number: int) -> str:
        return f"https://github.com/{self.repo}/pull/{number}"


@dataclass
class _StubTool:
    """GITHUB_ACCESS=stub: records calls, returns made-up numbers, passes CI. Nothing leaves the machine."""

    calls: list[tuple[str, dict]] = field(default_factory=list)
    functions: list[Any] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.functions = [type("F", (), {"name": n})() for tools in NODE_TOOLS.values() for n in tools]

    async def call_tool(self, name: str, **args: Any) -> list[Content]:
        self.calls.append((name, args))
        if name in ("issue_write", "create_pull_request"):
            kind = "issues" if name == "issue_write" else "pull"
            result: Any = {"url": f"https://github.com/{repo()}/{kind}/{uuid.uuid4().int % 900 + 100}"}
        elif name == "pull_request_read" and args.get("method") == "get":
            result = {"head": {"sha": "0" * 40}}
        elif name == "pull_request_read":
            result = {"check_runs": [
                {"id": 1, "name": n, "status": "completed", "conclusion": "success", "output": {"title": "stub"}}
                for n in ("pytest", "gitleaks")
            ]}
        else:
            result = {"ok": True}
        return [Content.from_text(json.dumps(result))]


@asynccontextmanager
async def github(node: str) -> AsyncIterator[GitHub]:
    """A connected GitHub session for one node. Use with `async with`."""
    if access_mode() == "stub":
        yield GitHub(node, _StubTool())
        return
    from agent_framework_foundry_hosting import FoundryToolbox  # hosting-only dependency

    install_toolbox_handshake_workaround()
    project = os.environ["FOUNDRY_PROJECT_ENDPOINT"].rstrip("/")
    name = os.environ.get("GITHUB_TOOLBOX_NAME", DEFAULT_TOOLBOX_NAME)
    version = os.environ.get("GITHUB_TOOLBOX_VERSION", DEFAULT_TOOLBOX_VERSION)
    with DefaultAzureCredential() as credential:  # you locally, the agent identity when hosted
        tool = FoundryToolbox(
            credential,
            url=f"{project}/toolboxes/{name}/versions/{version}/mcp?api-version=v1",
            name=name,
            approval_mode="never_require",
        )
        async with tool:
            yield GitHub(node, tool)
