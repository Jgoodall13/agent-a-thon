"""review_panel: a group chat (Agent Framework GroupChatBuilder) that reviews the builders' code.

Participants: three reviewers, each with one area, and the author, who fixes what they find.
- Speaker order is deterministic (selection function, not an LLM): security, standards, ERP,
  then the author if anyone asked for changes, then the reviewers again.
- It ends when all three reviewers approve the same version (termination condition), or after
  MAX_REVIEW_ROUNDS review rounds; max_rounds is a second safety net.
- Every turn is structured output (ReviewerTurn / AuthorTurn), so the verdicts are parsed, not
  guessed. Code then re-runs the static checks on the revised files.

Least privilege: reviewers and the author see the code, the contract, the live field list and
the standards. No tools at all: they can't reach the ERP, GitHub or the network.
"""

import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from agent_framework import Agent, Message
from agent_framework_orchestrations import GroupChatBuilder

from .adapter import check_files, template_api
from .clients import make_chat_client
from .models import AuthorTurn, CodeArtifact, ErpContext, GeneratedFile, ReviewerTurn, ReviewNote

logger = logging.getLogger(__name__)

AUTHOR = "author"
REVIEWERS = {
    "security_reviewer": (
        "Security (security-checklist.md): secrets and credentials, input validation and size limits, "
        "what reaches logs (no secrets, keys or personal data), error details that leak internals, and "
        "anything that lets a partner read or change data it shouldn't."
    ),
    "standards_reviewer": (
        "Contract and CRONUS standards (integration-standards.md, testing-standards.md): paths, methods, field "
        "names, required and nullable fields, status codes and bodies exactly as the contract says; the "
        "error contract; idempotency through the template; and the tests: required scenarios present, "
        "named test_<operation>_<scenario>, and correct against the fake's documented behaviour and seed."
    ),
    "erp_reviewer": (
        "Business Central correctness (bc-api-playbook.md): only live API fields; the ready-order filter; "
        "never overwrite a different externalDocumentNumber; etags and one re-read on 412; the shipping "
        "steps (shipQuantity, shipAndInvoice, read the shipment back) under the per-order lock; never "
        "repeating an uncertain write; outstanding quantity is quantity - shippedQuantity."
    ),
}
MAX_REVIEW_ROUNDS = 3

REVIEWER_INSTRUCTIONS = """\
You are {name} on CRONUS USA's code review panel. The ERP Integrator's builders wrote a partner
adapter's operation modules on top of the CRONUS adapter template. The template is already
reviewed: don't review it, but do check that the code uses it correctly.

Your area: {focus}
Review only your area. Another reviewer covers the rest.

Blocking means one of these, on a path the partner or production will actually hit:
- the contract is violated (a certification scenario would fail);
- a bug: wrong data, a wrong status code, a crash, a write that can happen twice;
- a required test is missing, or a test would fail against the fake as documented;
- a security defect from the checklist;
- a CRONUS standard is broken as written.

Never blocking (list at most 2 of these, as non-blocking):
- style, naming, refactoring;
- hypothetical edge cases no real partner sends (huge numbers, exotic number formats, precision
  beyond what Business Central stores);
- scale-out concerns: the adapter runs as one replica, by design;
- races with people editing the same order in Business Central at the same moment, beyond the
  etag checks the standards require;
- anything only a template change can fix; say "template follow-up".

Failing closed is a correct fix: when a Business Central write's outcome is unknown, stopping with
a 503 and leaving the order for an operator, without writing again, meets the playbook. Don't
demand automatic recovery, rollback or reconciliation machinery.

How to review:
- At most 3 blocking findings: the most important ones.
- Be specific: the file, what's wrong, and the fix. Cite the standard (doc#section) from the
  excerpts when there is one.
- Don't repeat a finding another reviewer already raised this round.
- Rounds 2 and 3 are verification. The author's latest turn holds the current version of every
  file it changed. Check that the blocking findings from earlier rounds are fixed, and that the
  changes broke nothing. A new blocking finding is allowed only if the author's change caused it.
- verdict: APPROVED unless you have at least one blocking finding. The integration engineer
  reviews the pull request as well, and CI runs the tests.
"""

AUTHOR_INSTRUCTIONS = """\
You are the author on CRONUS USA's code review panel: you wrote this partner adapter's operation
modules on top of the CRONUS adapter template. Fix every blocking finding the reviewers raised
since your last turn.

- Return every file you change, complete. Leave unchanged files out. Never touch template modules.
- If a blocking finding is wrong, or needs a template change, don't change the code; say why in
  replies.
- Fix a non-blocking finding only if it's a one-line change.
- Prefer the smallest correct fix. Don't add infrastructure (journals, fences, distributed locks):
  the template's idempotency store and per-order lock are the concurrency controls.
- When a write's outcome is unknown, fail closed: return a 503 problem and don't write again.
  Don't build automatic rollback or reconciliation; an operator handles that case.
- Keep the tests passing against the fake: update tests when behaviour changes.
"""


@dataclass
class ReviewOutcome:
    verdict: str
    rounds: int
    transcript: list[ReviewNote]
    files: dict[str, str]
    author_replies: list[str] = field(default_factory=list)


def _turns(conversation: list[Message]) -> list[tuple[str, str]]:
    names = {AUTHOR, *REVIEWERS}
    return [(m.author_name, m.text) for m in conversation if m.author_name in names and m.text]


def _since_author(turns: list[tuple[str, str]]) -> list[tuple[str, str]]:
    last = max((i for i, (name, _) in enumerate(turns) if name == AUTHOR), default=-1)
    return turns[last + 1 :]


def _reviewer_turn(text: str) -> ReviewerTurn | None:
    try:
        return ReviewerTurn.model_validate_json(text)
    except ValueError:
        logger.warning("review_panel: unparseable reviewer turn: %s", text[:200])
        return None


def select_speaker(state) -> str:  # noqa: ANN001 - GroupChatState
    """Each reviewer once per round, in order; then the author."""
    spoken = {name for name, _ in _since_author(_turns(state.conversation))}
    return next((r for r in REVIEWERS if r not in spoken), AUTHOR)


class _Termination:
    """Stops on unanimous approval, or when the last allowed round still has blocking findings.

    It runs after every turn, so it also reports each turn as it happens (`on_turn`): the panel
    takes minutes, and the chat shows it working. And it keeps the latest conversation, because
    the group chat's own output is only a completion message.
    """

    def __init__(self, on_turn: Callable[[str], Awaitable[None]] | None = None) -> None:
        self.conversation: list[Message] = []
        self.on_turn = on_turn
        self._reported = 0

    async def __call__(self, conversation: list[Message]) -> bool:
        self.conversation = list(conversation)
        turns = _turns(conversation)
        if self.on_turn:
            for index in range(self._reported, len(turns)):
                await self.on_turn(_turn_line(turns[: index + 1]))
            self._reported = len(turns)
        this_round = [(n, t) for n, t in _since_author(turns) if n in REVIEWERS]
        if len({n for n, _ in this_round}) < len(REVIEWERS):
            return False
        if all((v := _reviewer_turn(t)) and v.verdict == "APPROVED" for _, t in this_round):
            return True
        review_rounds = 1 + sum(1 for n, _ in turns if n == AUTHOR)
        return review_rounds >= MAX_REVIEW_ROUNDS


def _turn_line(turns: list[tuple[str, str]]) -> str:
    """One chat line for the newest turn."""
    name, text = turns[-1]
    round_no = 1 + sum(1 for n, _ in turns[:-1] if n == AUTHOR)
    if name == AUTHOR:
        try:
            turn = AuthorTurn.model_validate_json(text)
            changed = ", ".join(f"`{f.path}`" for f in turn.files) or "no files"
            return f"**review_panel** · round {round_no} · `author` revised {changed}.\n\n"
        except ValueError:
            return f"**review_panel** · `author` replied.\n\n"
    review = _reviewer_turn(text)
    if not review:
        return f"**review_panel** · round {round_no} · `{name}` replied.\n\n"
    blocking = [f for f in review.findings if f.blocking]
    if review.verdict == "APPROVED":
        return f"**review_panel** · round {round_no} · `{name}`: approved. {review.summary}\n\n"
    first = blocking[0] if blocking else None
    detail = f" First: `{first.file}`: {first.issue[:220]}{'...' if len(first.issue) > 220 else ''}" if first else ""
    return f"**review_panel** · round {round_no} · `{name}`: {len(blocking)} blocking finding(s).{detail}\n\n"


def _task(
    artifacts: list[CodeArtifact], contract_text: str, erp: ErpContext, standards: str, notes: list[str]
) -> str:
    files = [f for a in artifacts for f in a.files]
    problems = [p for a in artifacts for p in a.problems]
    fields = {e.entity: e.available_fields for e in erp.entities}
    return (
        "Review this partner adapter's generated code.\n\n"
        + ("Plan notes and the engineer's decisions:\n" + "\n".join(f"- {n}" for n in notes) + "\n\n" if notes else "")
        + ("The static code checks found:\n" + "\n".join(f"- {p}" for p in problems) + "\n\n" if problems else "")
        + f"{template_api(contract_text)}\n"
        f"Live Business Central API v2.0 fields (complete):\n```json\n{json.dumps(fields)}\n```\n\n"
        f"The partner's contract:\n```yaml\n{contract_text}\n```\n\n"
        f"CRONUS standards (from the knowledge base):\n{standards}\n\n"
        "The generated files:\n\n" + "\n\n".join(f"=== {f.path}\n```python\n{f.content}\n```" for f in files)
    )


async def run_review(
    artifacts: list[CodeArtifact],
    *,
    contract_text: str,
    erp: ErpContext,
    standards: str,
    notes: list[str],
    on_turn: Callable[[str], Awaitable[None]] | None = None,
) -> ReviewOutcome:
    client = make_chat_client()
    reviewers = [
        Agent(
            client=client,
            name=name,
            description=focus,
            instructions=REVIEWER_INSTRUCTIONS.format(name=name, focus=focus),
            default_options={"response_format": ReviewerTurn},
        )
        for name, focus in REVIEWERS.items()
    ]
    author = Agent(
        client=client,
        name=AUTHOR,
        description="Wrote the code; fixes blocking findings.",
        instructions=AUTHOR_INSTRUCTIONS,
        default_options={"response_format": AuthorTurn},
    )
    termination = _Termination(on_turn)
    workflow = GroupChatBuilder(
        name="review_panel",
        participants=[*reviewers, author],
        selection_func=select_speaker,
        termination_condition=termination,
        max_rounds=MAX_REVIEW_ROUNDS * (len(REVIEWERS) + 1),
    ).build()
    await workflow.run(_task(artifacts, contract_text, erp, standards, notes))

    files = {f.path: f.content for a in artifacts for f in a.files}
    transcript: list[ReviewNote] = []
    replies: list[str] = []
    round_no = 1
    for name, text in _turns(termination.conversation):
        if name == AUTHOR:
            try:
                turn = AuthorTurn.model_validate_json(text)
            except ValueError:
                logger.warning("review_panel: unparseable author turn: %s", text[:200])
                continue
            revised = {re.sub(r"^partners/[^/]+/", "", f.path.strip().lstrip("./")): f.content for f in turn.files}
            files.update({p: t for p, t in revised.items() if p in files})
            replies += turn.replies
            round_no += 1
            continue
        review = _reviewer_turn(text)
        if review:
            transcript.append(
                ReviewNote(round=round_no, reviewer=name, verdict=review.verdict, notes=review.summary, findings=review.findings)
            )
    last_round = [n for n in transcript if n.round == round_no]
    approved = len(last_round) == len(REVIEWERS) and all(n.verdict == "APPROVED" for n in last_round)
    return ReviewOutcome(
        verdict="APPROVED" if approved else "REJECTED",
        rounds=max((n.round for n in transcript), default=0),
        transcript=transcript,
        files=files,
        author_replies=replies,
    )


def revised_artifacts(artifacts: list[CodeArtifact], files: dict[str, str], erp: ErpContext) -> list[CodeArtifact]:
    """The artifacts with the panel's revisions applied and the static checks re-run."""
    result = []
    for artifact in artifacts:
        mine = {f.path: files.get(f.path, f.content) for f in artifact.files}
        result.append(
            artifact.model_copy(
                update={
                    "files": [GeneratedFile(path=p, content=t) for p, t in sorted(mine.items())],
                    "problems": check_files(mine, artifact.operation_ids, erp),
                }
            )
        )
    return result
