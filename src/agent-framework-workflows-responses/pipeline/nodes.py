"""Pipeline nodes (workflow executors) for the ERP Integrator.

Real (Phase 1): intake, contract_analyst, erp_analyst.
Stubs: integration_planner (real once the Search knowledge base is connected), builder,
review_panel, publisher, test_monitor and release. A stub returns fake but realistic data
with no model calls, and keeps its input/output model, so each one can be swapped for its
real implementation on its own.
"""

import logging
import uuid
from typing import Never

from agent_framework import Agent, Content, Executor, Message, WorkflowContext, handler, response_handler

from .bc_mcp import BusinessCentralAuthError, available_fields, business_central_tool
from .clients import make_chat_client
from .contracts import ContractNotFoundError, contract_operations, fetch_contract
from .models import (
    BuildPlan,
    CheckResult,
    CodeArtifact,
    CodeBatch,
    ContractSpec,
    ErpContext,
    GeneratedFile,
    MergeApproved,
    OnboardingRequest,
    PanelVerdict,
    PlanGap,
    PullRequestRef,
    ReleaseNote,
    ReviewNote,
    TestReport,
    WorkPackage,
)

logger = logging.getLogger(__name__)

# Workflow-state keys (ctx.set_state is checkpointed with the workflow; executor attributes are not).
STATE_REQUEST = "request"
STATE_CONTRACT = "contract"
STATE_ERP = "erp"
STATE_PLAN = "plan"
STATE_VERDICT = "verdict"
STATE_PR = "pull_request"
STATE_TESTS = "tests"


def _last_user_text(messages: list[Message]) -> str:
    for message in reversed(messages):
        if message.role == "user" and message.text:
            return message.text.strip()
    return ""


# --------------------------------------------------------------------------- intake

INTAKE_INSTRUCTIONS = """\
You are `intake` in CRONUS USA's ERP Integrator. You turn a partner-onboarding request into
structured fields.
- Use only what the message says. Don't invent contacts, dates or file names.
- partner_slug: the partner's name in lowercase kebab-case.
- contract_file: the contract's file name exactly as written. If none is mentioned, use
  '<partner_slug>.openapi.yaml'.
- goal: one plain sentence.
"""


class Intake(Executor):
    """Free-text onboarding request -> OnboardingRequest (LLM, structured output)."""

    @handler
    async def from_chat(self, messages: list[Message], ctx: WorkflowContext[OnboardingRequest, str]) -> None:
        text = _last_user_text(messages)
        agent = Agent(client=make_chat_client(), instructions=INTAKE_INSTRUCTIONS, name="intake")
        response = await agent.run(text, options={"response_format": OnboardingRequest})
        request = response.value.model_copy(update={"raw_text": text})
        ctx.set_state(STATE_REQUEST, request.model_dump(mode="json"))
        await ctx.yield_output(
            f"**intake**: {request.partner_name} ({request.partner_type}). "
            f"Contract `{request.contract_file}`. Goal: {request.goal}\n"
        )
        await ctx.send_message(request)


# --------------------------------------------------------------------------- fan-out: contract + ERP analysis in parallel

CONTRACT_INSTRUCTIONS = """\
You are `contract_analyst` in CRONUS USA's ERP Integrator. You read a partner's API contract
and report exactly what it requires, as structured data.
- Cover every operation in the contract. Use the contract's own names for operations and fields.
- request_fields: path, query and header parameters (write headers as 'header <Name>') and
  body fields. Use dotted paths for nesting and [] for arrays, e.g. 'lines[].quantityShipped'.
- rules: per operation, the behaviour the contract requires: status codes for conflicts,
  idempotent replays, when something must stop appearing in a list, and so on.
- cross_cutting: requirements for every call: auth, idempotency, errors, latency, formats,
  forward compatibility.
- certification: every scenario the contract lists, as 'ID: name - expectation'.
- ambiguities: at most 6, most important first, one sentence each: what a CRONUS engineer must
  decide or ask the partner about, such as fields whose source on our side isn't obvious, or
  behaviour the contract leaves unclear. Skip anything the contract already answers.
- Don't map anything to CRONUS's ERP. Another agent does that.
"""


class ContractAnalyst(Executor):
    """The partner's OpenAPI contract -> ContractSpec (LLM), checked for coverage in code."""

    @handler
    async def analyse(self, request: OnboardingRequest, ctx: WorkflowContext[ContractSpec, str]) -> None:
        try:
            contract = await fetch_contract(request.partner_slug, request.contract_file)
        except ContractNotFoundError as error:
            await ctx.yield_output(f"**contract_analyst**: stopped. {error}\n")
            return

        expected = {op_id for op_id, _, _ in contract_operations(contract)}
        agent = Agent(client=make_chat_client(), instructions=CONTRACT_INSTRUCTIONS, name="contract_analyst")
        prompt = (
            f"Partner: {request.partner_name} ({request.partner_type}). Contract file: {request.contract_file}.\n\n"
            f"```yaml\n{contract}\n```"
        )
        spec: ContractSpec = (await agent.run(prompt, options={"response_format": ContractSpec})).value

        missing = expected - {op.operation_id for op in spec.operations}
        if missing:  # one corrective retry, then record what's still missing
            retry = f"{prompt}\n\nYour previous answer missed these operations: {', '.join(sorted(missing))}. Cover every operation."
            spec = (await agent.run(retry, options={"response_format": ContractSpec})).value
            missing = expected - {op.operation_id for op in spec.operations}
            if missing:
                spec.ambiguities.append(f"contract_analyst did not analyse: {', '.join(sorted(missing))}")

        ctx.set_state(STATE_CONTRACT, spec.model_dump(mode="json"))
        await ctx.yield_output(
            f"**contract_analyst**: {spec.title} v{spec.version} ({spec.direction}). "
            f"{len(spec.operations)} of {len(expected)} operations: "
            f"{', '.join(f'`{op.operation_id}`' for op in spec.operations)}. "
            f"{len(spec.ambiguities)} open question(s).\n"
        )
        await ctx.send_message(spec)


ERP_INSTRUCTIONS = """\
You are `erp_analyst` in CRONUS USA's ERP Integrator. Using the live ERP through your tools, you
find the Business Central (API v2.0) entities and fields a partner integration will read or
write. Your tools are read-only.

How to work:
1. Read the partner contract to see what data flows each way (orders, lines, customers, items,
   shipments, ...).
2. Find API actions with bc_actions_search: SearchMode 'keyword', ActionType ['List'], short
   comma-separated keywords such as 'sales, order'.
3. For every entity you use, call bc_actions_describe and take field names ONLY from its
   _availableFields list. Never infer a field from an action's description: descriptions can
   mention data the entity doesn't expose.
4. When the contract needs a piece of data that no API field holds (for example carrier or
   tracking numbers), check the tables: bc_data_find_tables (searchMode 'keyword'), then
   bc_data_get_table_schema (tableId, nameContains). If a table has it but no API v2.0 entity
   exposes it, that's a gap. Report it with the table and field names and the evidence.
5. Report the fields that matter for this integration (identity, references, status, dates,
   quantities, addresses), not every field.

What is NOT a gap:
- Writes. By design you can only see read (List) actions. Writing a field that a List action
  exposes (for example PATCH externalDocumentNumber) and bound actions such as shipAndInvoice
  are available to the integration and documented in CRONUS's Business Central playbook.
- Behaviour the integration code implements: idempotency, pagination, validation, filtering,
  formatting or code conversions.
- Anything a field you found already covers, even if it needs a filter or a transformation.
A gap is only data the contract needs that the API has no field for. Expect few gaps, often
zero or one.

Output rules:
- entities[].action is the exact action name you described.
- fields[].name is copied character for character from _availableFields. If you aren't sure a
  field exists, leave it out.
- gaps[].need: a short noun phrase, e.g. 'Carrier and package tracking numbers on shipments'.
- observations: at most 6, one sentence each, most important first: facts the planner needs,
  such as status values, which field holds an external reference, and data that could trip up
  the integration.
- Never invent an entity, action or field.
"""


class ErpAnalyst(Executor):
    """Live Business Central schema discovery over MCP -> ErpContext, verified in code."""

    @handler
    async def analyse(self, request: OnboardingRequest, ctx: WorkflowContext[ErpContext, str]) -> None:
        try:
            contract = await fetch_contract(request.partner_slug, request.contract_file)
        except ContractNotFoundError as error:
            await ctx.yield_output(f"**erp_analyst**: stopped. {error}\n")
            return

        prompt = (
            f"Integration goal: {request.goal}\nPartner: {request.partner_name} ({request.partner_type}).\n\n"
            f"Partner contract:\n```yaml\n{contract}\n```"
        )
        try:
            async with business_central_tool() as bc:
                agent = Agent(client=make_chat_client(), instructions=ERP_INSTRUCTIONS, name="erp_analyst", tools=bc)
                response = await agent.run(prompt, options={"response_format": ErpContext})
                erp: ErpContext = response.value
                erp = await self._verify(bc, erp)
        except BusinessCentralAuthError as error:
            await ctx.yield_output(f"**erp_analyst**: stopped. Business Central sign-in unavailable: {error}\n")
            return

        tool_calls = sum(1 for m in response.messages for c in m.contents if c.type == "function_call")
        ctx.set_state(STATE_ERP, erp.model_dump(mode="json"))
        removed = (
            f" Removed {len(erp.unverified_fields)} field(s) not in the live schema: {', '.join(erp.unverified_fields)}."
            if erp.unverified_fields
            else " Every field verified against the live schema."
        )
        await ctx.yield_output(
            f"**erp_analyst**: {len(erp.entities)} Business Central entities "
            f"({', '.join(f'`{e.entity}`' for e in erp.entities)}), {len(erp.gaps)} gap(s)"
            + (f": {'; '.join(g.need for g in erp.gaps)}" if erp.gaps else "")
            + f". {tool_calls} live MCP tool calls.{removed}\n"
        )
        await ctx.send_message(erp)

    @staticmethod
    async def _verify(bc, erp: ErpContext) -> ErpContext:
        """Hard rule, enforced in code: drop any field the live API doesn't expose."""
        unverified: list[str] = []
        for entity in erp.entities:
            real = await available_fields(bc, entity.action)
            if real is None:
                unverified += [f"{entity.entity}.{f.name}" for f in entity.fields]
                entity.fields = []
                continue
            unverified += [f"{entity.entity}.{f.name}" for f in entity.fields if f.name not in real]
            entity.fields = [f for f in entity.fields if f.name in real]
        erp.entities = [e for e in erp.entities if e.fields]
        erp.unverified_fields = unverified
        if unverified:
            logger.warning("erp_analyst proposed fields not in the live schema: %s", unverified)
        return erp


# --------------------------------------------------------------------------- fan-in: planning (stub)


class IntegrationPlanner(Executor):
    """ContractSpec + ErpContext -> BuildPlan.

    STUB until the Search knowledge base is connected: one work package per operation, gaps
    carried over from erp_analyst, open questions from contract_analyst, no field mappings yet.
    Real version: LLM with structured output, grounded in the KB, citing doc#section.
    """

    @handler
    async def plan(self, results: list[ContractSpec | ErpContext], ctx: WorkflowContext[BuildPlan, str]) -> None:
        contract = next(r for r in results if isinstance(r, ContractSpec))
        erp = next(r for r in results if isinstance(r, ErpContext))
        request = OnboardingRequest.model_validate(ctx.get_state(STATE_REQUEST))
        plan = BuildPlan(
            partner_slug=request.partner_slug,
            mappings=[],
            packages=[
                WorkPackage(id=f"pkg-{i + 1}", operation_ids=[op.operation_id], summary=f"{op.method} {op.path}")
                for i, op in enumerate(contract.operations)
            ],
            gaps=[
                PlanGap(
                    description=f"{gap.need.rstrip('.')}. In Business Central: {', '.join(gap.table_fields)}; "
                    "not exposed by API v2.0.",
                    options=["Drop it for v1 and document the limitation", "Custom API page (AL extension)"],
                    recommendation="Drop it for v1 and document it; the engineer decides.",
                    blocking=False,
                )
                for gap in erp.gaps
            ],
            open_questions=contract.ambiguities,
            citations=[],
        )
        ctx.set_state(STATE_PLAN, plan.model_dump(mode="json"))
        await ctx.yield_output(
            f"**integration_planner** _(stub)_: {len(plan.packages)} work package(s), "
            f"{len(plan.gaps)} gap(s), {len(plan.open_questions)} open question(s).\n"
        )
        await ctx.send_message(plan)


# --------------------------------------------------------------------------- fan-out: builders (stub)


class Builder(Executor):
    """Builds its shard of the work packages (packages[shard_index::shard_count]).

    STUB. Real version (Phase 2): LLM writes the FastAPI route, the Business Central client
    calls and pytest tests per package, grounded in the coding and testing standards.
    """

    def __init__(self, id: str, *, shard_index: int, shard_count: int) -> None:
        super().__init__(id)
        self.shard_index = shard_index
        self.shard_count = shard_count

    @handler
    async def build(self, plan: BuildPlan, ctx: WorkflowContext[CodeBatch]) -> None:
        root = f"partners/{plan.partner_slug}"
        artifacts = [
            CodeArtifact(
                package_id=pkg.id,
                operation_ids=pkg.operation_ids,
                files=[
                    GeneratedFile(path=f"{root}/app/routes/{op}.py", summary=f"FastAPI route for {op}")
                    for op in pkg.operation_ids
                ],
                tests=[f"{root}/tests/test_{op}.py" for op in pkg.operation_ids],
                citations=["integration-standards.md#idempotency", "testing-standards.md#required-tests"],
            )
            for pkg in plan.packages[self.shard_index :: self.shard_count]
        ]
        await ctx.send_message(CodeBatch(worker_id=self.id, artifacts=artifacts))


# --------------------------------------------------------------------------- group chat (stub)

REVIEWERS = ("security", "standards", "erp_expert")
MAX_REVIEW_ROUNDS = 3


class ReviewPanel(Executor):
    """Fan-in of all builders -> bounded review among reviewer agents.

    STUB. Real version (Phase 2): GroupChatBuilder with an author plus these reviewers,
    deterministic speaker order, unanimous APPROVED to finish, at most MAX_REVIEW_ROUNDS.
    """

    @handler
    async def review(self, batches: list[CodeBatch], ctx: WorkflowContext[PanelVerdict]) -> None:
        artifacts = sorted((a for b in batches for a in b.artifacts), key=lambda a: a.package_id)
        transcript: list[ReviewNote] = []
        verdict = "REJECTED"
        for round_no in range(1, MAX_REVIEW_ROUNDS + 1):
            notes = [self._turn(r, round_no) for r in REVIEWERS]
            transcript.extend(notes)
            if all(n.verdict == "APPROVED" for n in notes):
                verdict = "APPROVED"
                break
        result = PanelVerdict(verdict=verdict, rounds=round_no, transcript=transcript, artifacts=artifacts)
        ctx.set_state(STATE_VERDICT, result.model_dump(mode="json"))
        await ctx.send_message(result)

    @staticmethod
    def _turn(reviewer: str, round_no: int) -> ReviewNote:
        if reviewer == "erp_expert" and round_no == 1:  # stub script: one realistic catch, then sign-off
            return ReviewNote(
                round=round_no,
                reviewer=reviewer,
                verdict="CHANGES_REQUESTED",
                notes="acknowledgeOrder overwrites externalDocumentNumber unconditionally; it must return 409 "
                "when the field already holds a different value (bc-api-playbook.md#external-document-no).",
            )
        return ReviewNote(round=round_no, reviewer=reviewer, verdict="APPROVED", notes="Looks good.")


# --------------------------------------------------------------------------- ship loop (stubs)

STUB_REPO = "cronus-usa-demo/cronus-integrations"


class Publisher(Executor):
    """Opens the draft PR. STUB (Phase 3: GitHub MCP via the toolbox)."""

    @handler
    async def publish(self, verdict: PanelVerdict, ctx: WorkflowContext[PullRequestRef]) -> None:
        plan = BuildPlan.model_validate(ctx.get_state(STATE_PLAN))
        pr = PullRequestRef(
            repo=STUB_REPO,
            number=1,
            url=f"https://github.com/{STUB_REPO}/pull/1",
            branch=f"partner/{plan.partner_slug}",
            draft=True,
        )
        ctx.set_state(STATE_PR, pr.model_dump(mode="json"))
        await ctx.send_message(pr)


class TestMonitor(Executor):
    """Waits for CI on the PR and summarises it. STUB (Phase 3)."""

    @handler
    async def watch(self, pr: PullRequestRef, ctx: WorkflowContext[TestReport]) -> None:
        report = TestReport(
            status="passed",
            checks=[
                CheckResult(name="pytest", conclusion="success", summary="Unit and endpoint tests pass."),
                CheckResult(name="schemathesis", conclusion="success", summary="Responses conform to the contract."),
                CheckResult(name="gitleaks", conclusion="success", summary="No secrets found."),
            ],
            deviations=[],
        )
        ctx.set_state(STATE_TESTS, report.model_dump(mode="json"))
        await ctx.send_message(report)


# --------------------------------------------------------------------------- human in the loop


class HumanApproval(Executor):
    """Pauses the workflow until the integration engineer approves the merge.

    Emits a function_approval_request, which the Foundry hosting layer surfaces as an
    MCP-style approval request. Plain chat replies ("approve" / anything else) also work,
    see ChatFriendlyWorkflowAgent. The workflow is checkpointed while it waits.
    """

    @handler
    async def request_approval(self, report: TestReport, ctx: WorkflowContext[MergeApproved, str]) -> None:
        request = OnboardingRequest.model_validate(ctx.get_state(STATE_REQUEST))
        pr = PullRequestRef.model_validate(ctx.get_state(STATE_PR))
        await ctx.yield_output(_approval_summary(ctx, report))

        request_id = f"approval-{uuid.uuid4().hex[:12]}"
        call = Content.from_function_call(
            call_id=request_id,
            id=request_id,
            name="merge_integration_pr",
            arguments={"partner": request.partner_name, "pull_request": pr.url, "ci": report.status},
        )
        approval = Content.from_function_approval_request(id=request_id, function_call=call)
        await ctx.request_info(approval, Content, request_id=request_id)

    @response_handler
    async def on_decision(
        self, original_request: Content, response: Content, ctx: WorkflowContext[MergeApproved, str]
    ) -> None:
        notes = (response.additional_properties or {}).get("notes", "")
        if response.approved:
            await ctx.send_message(MergeApproved(approver_notes=notes))
        else:
            await ctx.yield_output(
                "**Merge rejected.** The PR stays open as a draft." + (f"\n\nYour notes: _{notes}_" if notes else "")
            )


def _approval_summary(ctx: WorkflowContext, report: TestReport) -> str:
    request = OnboardingRequest.model_validate(ctx.get_state(STATE_REQUEST))
    contract = ContractSpec.model_validate(ctx.get_state(STATE_CONTRACT))
    erp = ErpContext.model_validate(ctx.get_state(STATE_ERP))
    plan = BuildPlan.model_validate(ctx.get_state(STATE_PLAN))
    verdict = PanelVerdict.model_validate(ctx.get_state(STATE_VERDICT))
    pr = PullRequestRef.model_validate(ctx.get_state(STATE_PR))

    lines = [
        "",
        f"## {request.partner_name}: integration ready for approval",
        "",
        f"**Contract**: {contract.title} v{contract.version} ({contract.direction}). Auth: {contract.auth}",
    ]
    lines += [f"- `{op.method} {op.path}` ({op.operation_id}): {op.purpose}" for op in contract.operations]
    lines += ["", "**Business Central** (live, read-only):"]
    lines += [f"- `{e.entity}`: {', '.join(f.name for f in e.fields)}" for e in erp.entities]
    lines += [f"- {obs}" for obs in erp.observations]
    if plan.gaps:
        lines += ["", "**Gaps** (no API v2.0 field; the engineer decides):"]
        lines += [f"- {g.description} Recommendation: {g.recommendation}" for g in plan.gaps]
    if plan.open_questions:
        lines += ["", "**Open questions:**"]
        lines += [f"- {q}" for q in plan.open_questions]
    lines += [
        "",
        f"**Build** _(stub)_: {len(verdict.artifacts)} package(s); review panel {verdict.verdict} "
        f"after {verdict.rounds} round(s).",
    ]
    lines += [f"- R{n.round} `{n.reviewer}`: {n.notes}" for n in verdict.transcript if n.verdict != "APPROVED"]
    lines += [
        f"**Pull request** _(stub)_: {pr.url} (draft). CI {report.status}: "
        + ", ".join(f"{c.name} {c.conclusion}" for c in report.checks),
        "",
        "Reply **approve** to merge, or **reject** with notes.",
    ]
    return "\n".join(lines)


# --------------------------------------------------------------------------- final step (stub)


class Release(Executor):
    """Merges the PR, moves the board card, notifies people. STUB (Phase 3)."""

    @handler
    async def release(self, approved: MergeApproved, ctx: WorkflowContext[Never, str]) -> None:
        request = OnboardingRequest.model_validate(ctx.get_state(STATE_REQUEST))
        pr = PullRequestRef.model_validate(ctx.get_state(STATE_PR))
        note = ReleaseNote(
            partner=request.partner_name,
            pr_url=pr.url,
            board_status="Partner Testing",
            notifications=[f"{request.partner_name} integration team: ready for testing", "Integration engineer"],
        )
        await ctx.yield_output(
            f"**Merged** _(stub)_: {note.pr_url}. Board card moved to *{note.board_status}*."
            + (f"\n\nApprover notes: _{approved.approver_notes}_" if approved.approver_notes else "")
        )
