"""Pipeline nodes (workflow executors) for the ERP Integrator.

Every node is real: intake, contract_analyst, erp_analyst, integration_planner, engineer_escalation,
builder x3, review_panel, publisher, test_monitor, human_approval and release. Each keeps its
Pydantic input/output model (pipeline/models.py) and yields one progress line for the chat.

LLM nodes build an Agent per run with structured output and only their own tools. The ship-loop
nodes (publisher, test_monitor, release) are code: they call GitHub through the toolbox with a
per-node tool allowlist (pipeline/github.py), so no model picks a GitHub action.
"""

import asyncio
import json
import logging
import os
import re
import time
import uuid
from pathlib import Path
from typing import Never

from agent_framework import Agent, Content, Executor, Message, WorkflowContext, handler, response_handler

from .adapter import allowed_paths, assemble_adapter, check_files, template_api
from .bc_mcp import BusinessCentralAuthError, BusinessCentralConsentRequired, available_fields, business_central_tool
from .clients import make_chat_client
from .contracts import ContractNotFoundError, contract_operations, fetch_contract
from .github import access_mode as github_access_mode, github
from .knowledge import KnowledgeBase, knowledge_base
from .review import revised_artifacts, run_review
from .telemetry import record
from .models import (
    BuildPlan,
    CheckResult,
    CodeArtifact,
    CodeBatch,
    ContractSpec,
    EngineerDecision,
    ErpContext,
    GeneratedFile,
    MergeApproved,
    OnboardingRequest,
    PackageCode,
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
STATE_CONTRACT_TEXT = "contract_text"  # the raw contract, for builders and the publisher
STATE_ERP = "erp"
STATE_PLAN = "plan"
STATE_VERDICT = "verdict"
STATE_PR = "pull_request"
STATE_TESTS = "tests"
STATE_RETRY = "retry_request"  # a request stopped on something the user can fix (sign-in); "continue" resumes it
STATE_AWAITING_ENGINEER = "awaiting_engineer"  # the plan is waiting on the engineer's chat reply
# Eval and observability signals (evals/): what erp_analyst called and what the planner retrieved.
STATE_ERP_TOOL_CALLS = "erp_tool_calls"
STATE_PLAN_SOURCES = "plan_sources"
STATE_APPROVAL_REQUESTED_AT = "approval_requested_at"

APPROVE_WORDS = {"approve", "approved", "yes", "y", "lgtm", "ship it", "go", "send it"}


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
- If the message isn't a request to onboard a partner, leave partner_name, partner_slug and
  contract_file empty.
"""

NOT_A_REQUEST = (
    "**intake**: that doesn't look like a partner-onboarding request, so nothing ran. Send one that "
    "names the partner, its API contract file and what the integration must do, for example: "
    "*Please onboard Fabrikam Logistics, our new 3PL. Their contract is fabrikam-logistics.openapi.yaml. "
    "They need to pull released sales orders, acknowledge them and confirm shipments.*\n\n"
)


class Intake(Executor):
    """Free-text onboarding request -> OnboardingRequest (LLM, structured output)."""

    @handler
    async def from_chat(
        self, messages: list[Message], ctx: WorkflowContext[OnboardingRequest | EngineerDecision, str]
    ) -> None:
        text = _last_user_text(messages)
        if ctx.get_state(STATE_AWAITING_ENGINEER):  # this turn is the engineer's answer to an escalation
            await ctx.send_message(EngineerDecision(text=text))
            return
        agent = Agent(client=make_chat_client(), instructions=INTAKE_INSTRUCTIONS, name="intake")
        response = await agent.run(text, options={"response_format": OnboardingRequest})
        request = response.value.model_copy(update={"raw_text": text})
        if not request.partner_slug.strip():
            retry = ctx.get_state(STATE_RETRY)  # workflow state survives across turns of one conversation
            if not retry:
                await ctx.yield_output(NOT_A_REQUEST)
                return
            request = OnboardingRequest.model_validate(retry)
            await ctx.yield_output(f"**intake**: picking up the {request.partner_name} request where it stopped.\n\n")
        ctx.set_state(STATE_RETRY, None)
        ctx.set_state(STATE_REQUEST, request.model_dump(mode="json"))
        await ctx.yield_output(
            f"**intake**: {request.partner_name} ({request.partner_type}). "
            f"Contract `{request.contract_file}`. Goal: {request.goal}\n\n"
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
            await ctx.yield_output(f"**contract_analyst**: stopped. {error}\n\n")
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
        ctx.set_state(STATE_CONTRACT_TEXT, contract)
        record(
            partner=request.partner_slug,
            operations_expected=len(expected),
            operations_missed=len(missing),
            ambiguities=len(spec.ambiguities),
        )
        await ctx.yield_output(
            f"**contract_analyst**: {spec.title} v{spec.version} ({spec.direction}). "
            f"{len(spec.operations)} of {len(expected)} operations: "
            f"{', '.join(f'`{op.operation_id}`' for op in spec.operations)}. "
            f"{len(spec.ambiguities)} open question(s).\n\n"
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
5. Before you report a gap or an observation, check CRONUS's Business Central playbook with
   search_standards (one or two calls). It records how CRONUS uses Business Central: status
   values, which field holds the partner's reference, how orders ship, and the known API gaps.
   Field names still come only from _availableFields, never from the playbook.
6. Report the fields that matter for this integration (identity, references, status, dates,
   quantities, addresses), not every field.

What is NOT a gap:
- Writes. By design you can only see read (List) actions. Writing a field that a List action
  exposes (for example PATCH externalDocumentNumber) and bound actions such as shipAndInvoice
  are available to the integration and documented in CRONUS's Business Central playbook.
- Behaviour the integration code implements: idempotency, pagination, validation, filtering,
  formatting or code conversions.
- Anything a field you found already covers, even if it needs a filter or a transformation.
- Partner data that Business Central has no field for at all, in any table: the partner's own
  IDs, timestamps or warehouse codes. The adapter validates and logs it; mention it in
  observations only if it matters.
A gap is only data a Business Central table holds that no API v2.0 field exposes, and the
contract needs it. Expect few gaps, often zero or one.

Output rules:
- entities[].action is the exact action name you described.
- fields[].name is copied character for character from _availableFields. If you aren't sure a
  field exists, leave it out.
- gaps[].need: a short noun phrase, e.g. 'Carrier and package tracking numbers on shipments'.
- observations: at most 6, one sentence each, most important first: facts you saw in the live
  schema or the playbook that the planner needs, such as status values, which field holds an
  external reference, and data that could trip up the integration. Facts, not advice: the
  planner decides how to build.
- Never invent an entity, action or field.
"""


ERP_MAX_SEARCHES = 3


class ErpAnalyst(Executor):
    """Live Business Central schema discovery over MCP, checked against the playbook -> ErpContext.

    Every field is verified in code against the live schema.
    """

    @handler
    async def analyse(self, request: OnboardingRequest, ctx: WorkflowContext[ErpContext, str]) -> None:
        try:
            contract = await fetch_contract(request.partner_slug, request.contract_file)
        except ContractNotFoundError as error:
            await ctx.yield_output(f"**erp_analyst**: stopped. {error}\n\n")
            return

        prompt = (
            f"Integration goal: {request.goal}\nPartner: {request.partner_name} ({request.partner_type}).\n\n"
            f"Partner contract:\n```yaml\n{contract}\n```"
        )
        try:
            async with business_central_tool() as bc, knowledge_base() as kb:
                agent = Agent(
                    client=make_chat_client(),
                    instructions=ERP_INSTRUCTIONS,
                    name="erp_analyst",
                    tools=[bc, kb.search_tool(max_calls=ERP_MAX_SEARCHES)],
                )
                response = await agent.run(prompt, options={"response_format": ErpContext})
                erp: ErpContext = response.value
                erp = await self._verify(bc, erp)
        except BusinessCentralConsentRequired as consent:
            await ctx.yield_output(
                "**erp_analyst**: I need to read Business Central's schema as you. "
                f"[Sign in to Business Central]({consent.consent_url}) (once; Foundry keeps the token, "
                "the agent never sees it), then reply **continue**.\n\n"
            )
            ctx.set_state(STATE_RETRY, request.model_dump(mode="json"))
            return
        except BusinessCentralAuthError as error:
            await ctx.yield_output(f"**erp_analyst**: stopped. Business Central sign-in unavailable: {error}\n\n")
            return
        except Exception as error:  # noqa: BLE001 - MCP/KB/network: stop visibly rather than plan on nothing
            logger.exception("erp_analyst failed")
            await ctx.yield_output(f"**erp_analyst**: stopped ({type(error).__name__}): {error}\n\n")
            return

        calls = [c.name for m in response.messages for c in m.contents if c.type == "function_call"]
        ctx.set_state(
            STATE_ERP_TOOL_CALLS,
            [
                {"name": c.name, "arguments": c.arguments if isinstance(c.arguments, (str, dict)) else str(c.arguments)}
                for m in response.messages
                for c in m.contents
                if c.type == "function_call"
            ],
        )
        playbook_searches = calls.count("search_standards")
        tool_calls = len(calls) - playbook_searches
        ctx.set_state(STATE_ERP, erp.model_dump(mode="json"))
        record(
            partner=request.partner_slug,
            bc_tool_calls=tool_calls,
            playbook_searches=playbook_searches,
            erp_gaps=len(erp.gaps),
            invented_fields_dropped=len(erp.unverified_fields),
        )
        removed = (
            f" Removed {len(erp.unverified_fields)} field(s) not in the live schema: {', '.join(erp.unverified_fields)}."
            if erp.unverified_fields
            else " Every field verified against the live schema."
        )
        await ctx.yield_output(
            f"**erp_analyst**: {len(erp.entities)} Business Central entities "
            f"({', '.join(f'`{e.entity}`' for e in erp.entities)}), {len(erp.gaps)} gap(s)"
            + (f": {'; '.join(g.need for g in erp.gaps)}" if erp.gaps else "")
            + f". {tool_calls} live MCP tool calls, {playbook_searches} playbook search(es).{removed}\n\n"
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
            entity.available_fields = sorted(real)  # the planner maps only onto these (it has no ERP access)
        erp.entities = [e for e in erp.entities if e.fields]
        erp.unverified_fields = unverified
        if unverified:
            logger.warning("erp_analyst proposed fields not in the live schema: %s", unverified)
        return erp


# --------------------------------------------------------------------------- fan-in: planning

PLANNER_INSTRUCTIONS = """\
You are `integration_planner` in CRONUS USA's ERP Integrator. From two analyses, the partner's
contract and the live Business Central schema, you write the build plan the builder agents follow.
You have no access to the ERP or the contract file. Your one tool, search_standards, searches
CRONUS's integration knowledge base.

How to work:
1. Search the standards before you plan. Cover at least: idempotency, the error contract, partner
   authentication and secrets, the Business Central rules for what you map (external document
   number, order status and ready orders, shipping an order, known API gaps), partner data with
   no Business Central field, escalation rules, and required tests. Up to 3 short queries per
   call; a few calls are enough.
2. Map every field the integration exchanges, operation by operation, request and response.
3. Split the work into packages a builder can write and test on its own: usually one per contract
   operation. Shared plumbing (partner auth, error format, idempotency store, the Business Central
   client) belongs to the first package that needs it; say so in its notes.
4. Turn every ERP gap into a decision for the engineer, with the options the standards give and
   a recommendation.

The standards are CRONUS's decisions. Where they already decide something (which field holds the
partner's reference, how an order ships and invoices, idempotency, concurrency, what to do with
partner data Business Central doesn't keep), apply it, cite it and put it in the package notes.
Don't reopen it as a gap or a question. The engineer reviews the whole plan anyway.

Mappings:
- erp_entity and erp_field come ONLY from the ERP context. erp_field is copied character for
  character from that entity's available_fields. Never invent or rename a field.
- When Business Central has no source or destination for a partner field, set erp_entity and
  erp_field to null, and make sure a gap or open question covers it.
- Bound actions (e.g. shipAndInvoice), filters and computed values go in transform.
- Headers, auth and idempotency keys aren't mappings; they go in package notes.

Citations:
- Cite only anchors shown as [cite: doc#section] in your search results, copied exactly.
  Anything else is removed by code.
- packages[].standards: the 3 to 8 sections most specific to that package. Sections that apply
  to every package (project layout, configuration, logging, CI) go on the first package only.
- gaps[].citations: the sections behind the options and the escalation.

Gaps and questions:
- A gap is what the Business Central playbook calls one: data a Business Central table holds
  that API v2.0 doesn't expose, and the contract needs. Start from erp_analyst's gaps; merge
  ones that share a cause. Partner data with no Business Central field at all is not a gap.
  Expect zero to two gaps.
- blocking: true when CRONUS's escalation rules say the engineer must decide. Say which rule.
- A partner field the contract makes optional, or one with a fallback the contract allows (a
  default value), is a package note, not a gap.
- open_questions: at most 4, one sentence each, only where the answer changes the code and
  neither the contract nor the standards settle it. Zero is fine. Don't repeat a gap.
"""

PLANNER_MAX_SEARCHES = 6


class IntegrationPlanner(Executor):
    """ContractSpec + ErpContext -> BuildPlan (LLM grounded in the knowledge base), verified in code.

    Least privilege: the planner gets the knowledge base and nothing else. It maps onto the
    live field lists erp_analyst captured, and code drops any ERP field or citation it can't
    trace to the live schema or to retrieved text.
    """

    @handler
    async def plan(self, results: list[ContractSpec | ErpContext], ctx: WorkflowContext[BuildPlan, str]) -> None:
        # Newest of each: a run that stopped part-way (e.g. at sign-in) can leave an older analysis in the fan-in.
        contract = [r for r in results if isinstance(r, ContractSpec)][-1]
        erp = [r for r in results if isinstance(r, ErpContext)][-1]
        if len(results) > 2:
            logger.info("integration_planner: %d analyses in the fan-in; using the newest of each.", len(results))
        request = OnboardingRequest.model_validate(ctx.get_state(STATE_REQUEST))
        prompt = (
            f"Partner: {request.partner_name} ({request.partner_type}), slug '{request.partner_slug}'.\n"
            f"Goal: {request.goal}\n\n"
            f"Contract analysis (contract_analyst):\n```json\n{contract.model_dump_json(indent=1)}\n```\n\n"
            "Live Business Central schema (erp_analyst; available_fields is the complete list per entity):\n"
            f"```json\n{erp.model_dump_json(indent=1, exclude={'unverified_fields'})}\n```"
        )
        try:
            async with knowledge_base() as kb:
                agent = Agent(
                    client=make_chat_client(),
                    instructions=PLANNER_INSTRUCTIONS,
                    name="integration_planner",
                    tools=[kb.search_tool(max_calls=PLANNER_MAX_SEARCHES)],
                )
                plan: BuildPlan = (await agent.run(prompt, options={"response_format": BuildPlan})).value
                plan = _verify_plan(plan, request, contract, erp, kb)
                queries, excerpts = len(kb.queries), len(kb.chunks)
                ctx.set_state(STATE_PLAN_SOURCES, [c.for_model() for c in kb.chunks.values()])
        except Exception as error:  # noqa: BLE001 - stop visibly; never hand builders an ungrounded plan
            logger.exception("integration_planner failed")
            await ctx.yield_output(f"**integration_planner**: stopped ({type(error).__name__}): {error}\n\n")
            return

        ctx.set_state(STATE_PLAN, plan.model_dump(mode="json"))
        mapped = sum(1 for m in plan.mappings if m.erp_field)
        blocking = [g for g in plan.gaps if g.blocking]
        record(
            partner=request.partner_slug,
            mappings=len(plan.mappings),
            mapped_to_erp=mapped,
            blocking_gaps=len(blocking),
            escalated=bool(blocking),
            unverified_mappings_cleared=len(plan.unverified_mappings),
            ungrounded_citations_dropped=len(plan.unverified_citations),
            kb_queries=queries,
        )
        checks = (
            "Every ERP field verified against the live schema"
            if not plan.unverified_mappings
            else f"{len(plan.unverified_mappings)} mapping(s) to fields not in the live schema were cleared"
        ) + (
            ", every citation found in retrieved text."
            if not plan.unverified_citations
            else f"; removed {len(plan.unverified_citations)} citation(s) not in retrieved text: "
            f"{', '.join(plan.unverified_citations)}."
        )
        await ctx.yield_output(
            f"**integration_planner**: {len(plan.mappings)} field mappings ({mapped} to Business Central fields), "
            f"{len(plan.packages)} work package(s), {len(plan.gaps)} gap(s)"
            + (f", {len(blocking)} needing the engineer" if blocking else "")
            + f", {len(plan.open_questions)} open question(s). Grounded in {len(plan.citations)} standards sections "
            f"({queries} knowledge-base queries, {excerpts} excerpts). {checks}\n\n"
        )
        await ctx.send_message(plan)


def _verify_plan(
    plan: BuildPlan, request: OnboardingRequest, contract: ContractSpec, erp: ErpContext, kb: KnowledgeBase
) -> BuildPlan:
    """Hard rules, enforced in code: no invented ERP fields, no unsupported citations, full coverage."""
    plan.partner_slug = request.partner_slug

    # 1. Every ERP field must be in that entity's live field list. Otherwise clear it (it becomes an
    #    unmapped partner field, which is honest) and record what the model proposed.
    live = {e.entity: set(e.available_fields) for e in erp.entities}
    plan.unverified_mappings = []
    for m in plan.mappings:
        if m.erp_field and m.erp_field not in live.get(m.erp_entity or "", set()):
            plan.unverified_mappings.append(f"{m.operation_id}: {m.partner_field} -> {m.erp_entity}.{m.erp_field}")
            m.transform = f"UNVERIFIED: {m.erp_entity}.{m.erp_field} is not in the live schema. {m.transform}".strip()
            m.erp_entity = m.erp_field = None
    if plan.unverified_mappings:
        logger.warning("integration_planner proposed fields not in the live schema: %s", plan.unverified_mappings)

    # 2. Every citation must point at a heading in text the KB actually returned.
    dropped: list[str] = []
    for item in [*plan.packages, *plan.gaps]:
        attr = "standards" if isinstance(item, WorkPackage) else "citations"
        grounded, ungrounded = kb.check(getattr(item, attr))
        setattr(item, attr, grounded)
        dropped += ungrounded
    plan.unverified_citations = list(dict.fromkeys(dropped))
    plan.citations = sorted({c for p in plan.packages for c in p.standards} | {c for g in plan.gaps for c in g.citations})

    # 3. Every contract operation is built by exactly one package; unknown operations are removed.
    known = [op.operation_id for op in contract.operations]
    claimed: set[str] = set()
    for pkg in plan.packages:
        pkg.operation_ids = [o for o in pkg.operation_ids if o in known and o not in claimed]
        claimed.update(pkg.operation_ids)
    plan.packages = [p for p in plan.packages if p.operation_ids]
    for op in contract.operations:
        if op.operation_id not in claimed:
            plan.packages.append(
                WorkPackage(
                    id=f"pkg-{len(plan.packages) + 1}",
                    operation_ids=[op.operation_id],
                    summary=f"{op.method} {op.path}: {op.purpose}",
                    notes=["Added by code: the planner left this operation out of every package."],
                    standards=[],
                )
            )
    plan.open_questions = plan.open_questions[:6]
    return plan


# --------------------------------------------------------------------------- human in the loop: plan escalation

STOP_WORDS = {"stop", "reject", "rejected", "no", "cancel", "halt", "abort"}


class EngineerEscalation(Executor):
    """Escalates blocking plan gaps to the integration engineer before anything is built.

    CRONUS's runbook (partner-onboarding-runbook.md#escalation-rules) says a needed Business
    Central field the API doesn't expose goes to the engineer. Catching it here is cheaper than
    finding it in CI. A plan without blocking gaps passes straight through.

    The engineer's reply: approve = take the recommendations; stop = halt; anything else is
    their own decision, recorded on every blocking gap, and the build continues with it.

    A conversational gate: the turn ends with the question, the plan waits in checkpointed workflow
    state, and intake routes the engineer's next message here. That's because an engineer decision
    is free text, and the Foundry playground both locks the chat box while an approval card is
    open and mishandles a second card in one conversation. The merge gate (human_approval) stays
    a request_info approval card.
    """

    @handler
    async def check(self, plan: BuildPlan, ctx: WorkflowContext[BuildPlan, str]) -> None:
        blocking = [g for g in plan.gaps if g.blocking]
        if not blocking:
            await ctx.send_message(plan)
            return

        request = OnboardingRequest.model_validate(ctx.get_state(STATE_REQUEST))
        await ctx.yield_output(_escalation_summary(request, plan, blocking))
        ctx.set_state(STATE_AWAITING_ENGINEER, True)

    @handler
    async def on_reply(self, reply: EngineerDecision, ctx: WorkflowContext[BuildPlan, str]) -> None:
        ctx.set_state(STATE_AWAITING_ENGINEER, None)
        text = reply.text.strip()
        word = text.lower().strip(" .!")
        if not text or word in STOP_WORDS:
            record(engineer_decision="stop")
            await ctx.yield_output(
                "**Build stopped.** The plan goes back to the integration engineer; the board card stays in "
                "*Needs Engineer*.\n\n"
            )
            return

        approved = word in APPROVE_WORDS
        record(engineer_decision="approve" if approved else "own decision")
        plan = BuildPlan.model_validate(ctx.get_state(STATE_PLAN))
        for gap in plan.gaps:
            if gap.blocking:
                gap.decision = f"Engineer accepted the recommendation: {gap.recommendation}" if approved else text
        ctx.set_state(STATE_PLAN, plan.model_dump(mode="json"))
        decided = "accepted the recommendation." if approved else f"decided: _{text}_"
        await ctx.yield_output(f"**engineer_escalation**: the engineer {decided} Building now.\n\n")
        await ctx.send_message(plan)


def _escalation_summary(request: OnboardingRequest, plan: BuildPlan, blocking: list[PlanGap]) -> str:
    lines = [
        "",
        f"## {request.partner_name}: the plan needs an engineer decision",
        "",
        f"The plan has {len(blocking)} blocking gap(s). CRONUS's escalation rules say the integration engineer "
        "decides before anything is built. Board card: *Needs Engineer* _(stub)_.",
    ]
    for i, gap in enumerate(blocking, 1):
        lines += ["", f"**{i}. {gap.description}**", "", "Options:"]
        lines += [f"- {option}" for option in gap.options]
        lines += ["", f"Recommendation: {gap.recommendation}"]
        if gap.citations:
            lines.append(f"_Sources: {', '.join(gap.citations)}_")
    others = len(plan.gaps) - len(blocking)
    mapped = sum(1 for m in plan.mappings if m.erp_field)
    lines += [
        "",
        f"The rest of the plan is ready: {len(plan.packages)} work package(s), {mapped} verified field mappings"
        + (f", {others} non-blocking gap(s)" if others else "")
        + ".",
        "",
        "Reply **approve** to accept the recommendation, write your own decision (for example, "
        "_drop tracking for v1 and document it_), or **stop** to halt the build.",
    ]
    return "\n".join(lines)


# --------------------------------------------------------------------------- fan-out: builders

BUILDER_INSTRUCTIONS = """\
You are a builder in CRONUS USA's ERP Integrator. You write one work package of a partner
adapter: production Python 3.13 (FastAPI, Pydantic v2) and its pytest tests, on top of the
CRONUS adapter template. A review panel and the integration engineer read your code, and CI
runs it. You never run it, so write code you are sure is correct.

Rules:
- Write exactly the files listed for your package, complete and importable as they are. No
  placeholders, no TODOs, no "...".
- Follow the partner contract exactly: paths, methods, field names, required and nullable
  fields, status codes and response bodies.
- Business Central: use only the entities and fields in the ERP context, copied exactly from
  available_fields. Never invent a field. Where Business Central has nothing for a partner
  field, do what the package notes and the engineer's gap decisions say.
- Use the template for authentication, problem details, idempotency, Business Central calls and
  retries, and per-order locking. Don't reimplement or modify any of it.
- In app/erp/ modules, every camelCase string must be a Business Central field or entity; name
  your own dictionary keys in snake_case, or return Pydantic models or dataclasses.
- Follow the package notes. Where a note asks for something the template already does, rely on
  the template. The adapter runs as one replica: the template's idempotency store and per-order
  lock are the concurrency controls. Don't build infrastructure (write journals, durable fences,
  distributed locks, background reconciliation); where a note asks for it, do the part that
  belongs in this code and say what's left in notes.
- Simple, correct code a reviewer can verify beats clever code. Handle the contract's cases and
  the standards' rules; don't defend against inputs no real partner sends.
- Tests: use the conftest fixtures and the fake's seed data exactly as documented. Cover the
  required scenarios from the testing standards that apply to your operation, plus the
  contract's certification scenarios for it. Prove what was and wasn't written by asserting on
  fake_bc.writes() or fake_bc.calls. Each test must pass against the fake as documented.
- Keep each module focused, about 80 to 250 lines, with short docstrings that cite the standard
  (doc#section) a rule comes from.
- The relevant standards are in the prompt. Use search_standards only for something they don't
  cover; you have at most 2 searches.
- citations: the doc#section anchors your code follows, copied exactly from [cite: ...] markers.
"""

BUILDER_MAX_SEARCHES = 2


class Builder(Executor):
    """Builds its shard of the work packages (packages[shard_index::shard_count]): LLM-written code
    on the CRONUS adapter template, then static checks in code (paths, syntax, ERP fields, secrets).

    Least privilege: the knowledge base and nothing else. No ERP, no GitHub, and it never runs code.
    """

    def __init__(self, id: str, *, shard_index: int, shard_count: int) -> None:
        super().__init__(id)
        self.shard_index = shard_index
        self.shard_count = shard_count

    @handler
    async def build(self, plan: BuildPlan, ctx: WorkflowContext[CodeBatch, str]) -> None:
        packages = plan.packages[self.shard_index :: self.shard_count]
        artifacts: list[CodeArtifact] = []
        if packages:
            contract = ContractSpec.model_validate(ctx.get_state(STATE_CONTRACT))
            erp = ErpContext.model_validate(ctx.get_state(STATE_ERP))
            contract_text = ctx.get_state(STATE_CONTRACT_TEXT) or ""
            for pkg in packages:
                started = time.monotonic()
                try:
                    artifact = await build_package(pkg, plan, contract, erp, contract_text, name=self.id)
                except Exception as error:  # noqa: BLE001 - the panel and the engineer see the failure
                    logger.exception("%s failed on %s", self.id, pkg.id)
                    artifact = CodeArtifact(
                        package_id=pkg.id,
                        operation_ids=pkg.operation_ids,
                        files=[],
                        citations=[],
                        problems=[f"The builder failed ({type(error).__name__}): {error}"],
                    )
                artifacts.append(artifact)
                await ctx.yield_output(_builder_progress(self.id, artifact, time.monotonic() - started))
        record(
            packages=[a.package_id for a in artifacts],
            files=sum(len(a.files) for a in artifacts),
            tests=sum(len(a.tests) for a in artifacts),
            static_problems=sum(len(a.problems) for a in artifacts),
        )
        await ctx.send_message(CodeBatch(worker_id=self.id, artifacts=artifacts))


async def build_package(
    pkg: WorkPackage, plan: BuildPlan, contract: ContractSpec, erp: ErpContext, contract_text: str, *, name: str
) -> CodeArtifact:
    operations = [op for op in contract.operations if op.operation_id in pkg.operation_ids]
    mappings = [m for m in plan.mappings if m.operation_id in pkg.operation_ids]
    used = {m.erp_entity for m in mappings if m.erp_entity}
    entities = [e for e in erp.entities if e.entity in used] or erp.entities
    wanted = sorted(allowed_paths(pkg.operation_ids))
    decisions = [
        f"- {g.description} Decision: {g.decision or 'none recorded'}. Recommendation was: {g.recommendation}"
        for g in plan.gaps
    ]
    async with knowledge_base() as kb:
        standards = await kb.prefetch(pkg.standards)
        agent = Agent(
            client=make_chat_client(),
            instructions=BUILDER_INSTRUCTIONS,
            name=name,
            tools=[kb.search_tool(max_calls=BUILDER_MAX_SEARCHES)],
        )
        prompt = (
            f"Partner: {plan.partner_slug}. Your package: {pkg.id}, operations {', '.join(pkg.operation_ids)}.\n"
            f"{pkg.summary}\n\nWrite exactly these files: {', '.join(wanted)}.\n\n"
            "Package notes from the plan:\n" + "\n".join(f"- {n}" for n in pkg.notes) + "\n\n"
            + ("Gaps and the engineer's decisions:\n" + "\n".join(decisions) + "\n\n" if decisions else "")
            + f"{template_api(contract_text)}\n"
            f"Contract operations (contract_analyst):\n```json\n"
            f"{json.dumps([op.model_dump(mode='json') for op in operations], indent=1)}\n```\n\n"
            f"Field mappings (integration_planner):\n```json\n"
            f"{json.dumps([m.model_dump(mode='json') for m in mappings], indent=1)}\n```\n\n"
            "Business Central entities (erp_analyst; available_fields is the complete live list):\n```json\n"
            f"{json.dumps([e.model_dump(mode='json') for e in entities], indent=1)}\n```\n\n"
            f"The partner's contract:\n```yaml\n{contract_text}\n```\n\n"
            f"Standards for this package (from the knowledge base):\n{standards}"
        )
        code: PackageCode = (await agent.run(prompt, options={"response_format": PackageCode})).value
        files = _normalise_files(code.files, plan.partner_slug)
        problems = check_files(files, pkg.operation_ids, erp)
        if problems:  # one corrective retry for the files with problems, then the panel sees what's left
            broken = sorted({p.split(":", 1)[0] for p in problems})
            retry = (
                f"{prompt}\n\nYou already answered. The code checks found these problems in your answer:\n"
                + "\n".join(f"- {p}" for p in problems)
                + f"\n\nReturn only these files, complete and fixed: {', '.join(broken)}. Your other files, unchanged:\n\n"
                + "\n\n".join(f"=== {p}\n{t}" for p, t in sorted(files.items()) if p not in broken)
            )
            fixed: PackageCode = (await agent.run(retry, options={"response_format": PackageCode})).value
            files.update({p: t for p, t in _normalise_files(fixed.files, plan.partner_slug).items() if p in broken})
            code.citations += fixed.citations
            problems = check_files(files, pkg.operation_ids, erp)
        grounded, ungrounded = kb.check([c for c in code.citations if c not in pkg.standards])
        citations = list(dict.fromkeys([c for c in code.citations if c in pkg.standards] + grounded))
        if ungrounded:
            logger.info("%s: dropped citations not in retrieved text: %s", name, ungrounded)
    return CodeArtifact(
        package_id=pkg.id,
        operation_ids=pkg.operation_ids,
        files=[GeneratedFile(path=p, content=t) for p, t in sorted(files.items())],
        tests=_test_names(files),
        citations=citations,
        notes=code.notes[:5],
        problems=problems,
    )


def _normalise_files(files: list[GeneratedFile], partner_slug: str) -> dict[str, str]:
    """path -> content, with paths relative to the partner folder."""
    prefix = f"partners/{partner_slug}/"
    return {f.path.strip().lstrip("./").removeprefix(prefix): f.content for f in files}


def _test_names(files: dict[str, str]) -> list[str]:
    return [m for path, text in files.items() if path.startswith("tests/") for m in re.findall(r"^def (test_\w+)", text, re.M)]


def _builder_progress(worker: str, artifact: CodeArtifact, seconds: float) -> str:
    lines = sum(f.content.count("\n") + 1 for f in artifact.files)
    checks = (
        "code checks passed"
        if not artifact.problems
        else f"{len(artifact.problems)} code-check problem(s) for the panel: {artifact.problems[0]}"
    )
    return (
        f"**{worker}**: {', '.join(f'`{o}`' for o in artifact.operation_ids)}: {len(artifact.files)} files, "
        f"{lines} lines, {len(artifact.tests)} tests, {len(artifact.citations)} standards cited; {checks} "
        f"({seconds:.0f}s).\n\n"
    )


# --------------------------------------------------------------------------- group chat: review panel


class ReviewPanel(Executor):
    """Fan-in of all builders -> review_panel group chat (pipeline/review.py: GroupChatBuilder with
    security, standards and ERP reviewers plus the author; deterministic speaker order; unanimous
    approval or at most 3 review rounds). Then the static checks run again on the revised code.

    The panel's verdict doesn't stop the run: the draft PR and the engineer's merge approval
    show it, and only the engineer merges.
    """

    @handler
    async def review(self, batches: list[CodeBatch], ctx: WorkflowContext[PanelVerdict, str]) -> None:
        latest = {b.worker_id: b for b in batches}  # newest batch per builder
        artifacts = sorted((a for b in latest.values() for a in b.artifacts), key=lambda a: a.package_id)
        if not any(a.files for a in artifacts):
            await ctx.yield_output("**review_panel**: stopped. The builders produced no code to review.\n\n")
            return
        plan = BuildPlan.model_validate(ctx.get_state(STATE_PLAN))
        erp = ErpContext.model_validate(ctx.get_state(STATE_ERP))
        contract_text = ctx.get_state(STATE_CONTRACT_TEXT) or ""
        notes = [f"Gap: {g.description} Engineer's decision: {g.decision or 'none'}" for g in plan.gaps]
        notes += [f"{a.package_id} builder: {n}" for a in artifacts for n in a.notes]
        anchors = list(dict.fromkeys([c for p in plan.packages for c in p.standards] + [c for a in artifacts for c in a.citations]))
        started = time.monotonic()
        try:
            async with knowledge_base() as kb:
                standards = await kb.prefetch(anchors)
            await ctx.yield_output(
                f"**review_panel**: group chat starting: `security_reviewer`, `standards_reviewer` and `erp_reviewer` "
                f"review {sum(len(a.files) for a in artifacts)} files against {len(anchors)} standards sections; "
                "the `author` fixes what they find.\n\n"
            )
            outcome = await run_review(
                artifacts,
                contract_text=contract_text,
                erp=erp,
                standards=standards,
                notes=notes,
                on_turn=ctx.yield_output,
            )
        except Exception as error:  # noqa: BLE001 - stop visibly; never publish unreviewed code
            logger.exception("review_panel failed")
            await ctx.yield_output(f"**review_panel**: stopped ({type(error).__name__}): {error}\n\n")
            return
        reviewed = revised_artifacts(artifacts, outcome.files, erp)
        result = PanelVerdict(
            verdict=outcome.verdict,
            rounds=outcome.rounds,
            transcript=outcome.transcript,
            artifacts=reviewed,
            author_replies=outcome.author_replies,
        )
        ctx.set_state(STATE_VERDICT, result.model_dump(mode="json"))
        record(
            verdict=result.verdict,
            review_rounds=result.rounds,
            static_problems_after_review=sum(len(a.problems) for a in reviewed),
        )
        await ctx.yield_output(_panel_progress(result, artifacts, time.monotonic() - started))
        await ctx.send_message(result)


def _panel_progress(result: PanelVerdict, before: list[CodeArtifact], seconds: float) -> str:
    """The panel's closing line. Each turn was already reported as it happened."""
    blocking = sum(1 for n in result.transcript for f in n.findings if f.blocking)
    lines = [
        f"**review_panel**: **{result.verdict}** after {result.rounds} round(s): {len(result.transcript)} reviews, "
        f"{blocking} blocking finding(s) raised ({seconds:.0f}s)."
    ]
    original = {f.path: f.content for a in before for f in a.files}
    changed = [f.path for a in result.artifacts for f in a.files if original.get(f.path) != f.content]
    if changed:
        lines.append(f"- The author revised {len(changed)} file(s): {', '.join(f'`{p}`' for p in changed)}.")
    problems = [p for a in result.artifacts for p in a.problems]
    lines.append(
        "- Code checks on the reviewed code: "
        + ("passed." if not problems else f"{len(problems)} problem(s): {'; '.join(problems[:3])}")
    )
    return "\n".join(lines) + "\n\n"


# --------------------------------------------------------------------------- ship loop: GitHub through the toolbox

WORKFLOW_FOR_RECORDS = "erp-integrator"  # recorded in integration.yaml
CI_CHECKS = ("pytest", "gitleaks")  # the partner-ci jobs; also the ruleset's required checks
CI_TIMEOUT_S = 540
CI_POLL_S = 15


class Publisher(Executor):
    """Opens the onboarding issue and a draft PR that closes it: the CRONUS adapter template, the
    reviewed code, integration.yaml and the README, as one commit on `partner/<slug>-<run>`.

    Code, not a model, decides every GitHub call (pipeline/github.py): the publisher may only open
    issues, create branches, push files and open PRs. CI is already in the repo and the token can't
    change it. The GitHub project board picks the issue and PR up by itself.

    Local dev only: with ERP_INTEGRATOR_OUTPUT_DIR set, the PR's files are also written there, so
    an engineer can read them and run the tests. The agent never runs them.
    """

    @handler
    async def publish(self, verdict: PanelVerdict, ctx: WorkflowContext[PullRequestRef, str]) -> None:
        request = OnboardingRequest.model_validate(ctx.get_state(STATE_REQUEST))
        contract = ContractSpec.model_validate(ctx.get_state(STATE_CONTRACT))
        plan = BuildPlan.model_validate(ctx.get_state(STATE_PLAN))
        files = assemble_adapter(
            request=request,
            contract=contract,
            contract_text=ctx.get_state(STATE_CONTRACT_TEXT) or "",
            erp=ErpContext.model_validate(ctx.get_state(STATE_ERP)),
            plan=plan,
            verdict=verdict,
            workflow=WORKFLOW_FOR_RECORDS,
        )
        if out := os.environ.get("ERP_INTEGRATOR_OUTPUT_DIR"):
            for path, text in files.items():
                target = Path(out) / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
            logger.info("publisher: wrote %d files to %s", len(files), out)

        branch = f"partner/{plan.partner_slug}-{uuid.uuid4().hex[:6]}"  # one branch per run, so re-runs never collide
        started = time.monotonic()
        try:
            async with github("publisher") as gh:
                issue = await gh.create_issue(
                    f"Onboard {request.partner_name} ({request.partner_type})", _issue_body(request, contract, plan)
                )
                await gh.create_branch(branch)
                await gh.push_files(
                    branch, files, f"{request.partner_name}: adapter from the ERP Integrator ({verdict.verdict.lower()} by the review panel)"
                )
                number = await gh.create_draft_pr(
                    f"{request.partner_name} adapter", _pr_body(request, plan, verdict, files, issue), branch
                )
                pr = PullRequestRef(
                    repo=gh.repo,
                    number=number,
                    url=gh.pr_url(number),
                    branch=branch,
                    draft=True,
                    issue_number=issue,
                    issue_url=gh.issue_url(issue),
                    files=len(files),
                    stub=github_access_mode() == "stub",
                )
        except Exception as error:  # noqa: BLE001 - toolbox/GitHub: stop visibly, nothing half-merged
            logger.exception("publisher failed")
            await ctx.yield_output(
                f"**publisher**: stopped ({type(error).__name__}): {error}\n\nThe reviewed code is in this run's "
                "checkpoint; nothing was merged. Check the `tb-github-write` toolbox and start a new chat.\n\n"
            )
            return
        ctx.set_state(STATE_PR, pr.model_dump(mode="json"))
        record(pull_request=pr.number, files=len(files), stub=pr.stub)
        await ctx.yield_output(
            f"**publisher**{' _(stub)_' if pr.stub else ''}: opened issue [#{pr.issue_number}]({pr.issue_url}) and draft PR "
            f"[#{pr.number}]({pr.url}) on `{branch}`: {len(files)} files in one commit "
            f"({time.monotonic() - started:.0f}s). CI is running.\n\n"
        )
        await ctx.send_message(pr)


def _issue_body(request: OnboardingRequest, contract: ContractSpec, plan: BuildPlan) -> str:
    lines = [
        f"**{request.partner_name}** ({request.partner_type}): {request.goal}",
        "",
        f"- Contract: `contract/{request.contract_file}`, {contract.title} v{contract.version} ({contract.direction})",
    ]
    if request.partner_contact:
        lines.append(f"- Partner contact: {request.partner_contact}")
    lines += [f"- Milestone: {m}" for m in request.milestones]
    lines += ["", "### Operations"]
    lines += [f"- `{op.method} {op.path}` (`{op.operation_id}`): {op.purpose}" for op in contract.operations]
    if plan.gaps:
        lines += ["", "### Gaps and the engineer's decisions"]
        lines += [
            f"- {'**Blocking.** ' if g.blocking else ''}{g.description} "
            + (f"**Decision:** {g.decision}" if g.decision else f"Recommendation: {g.recommendation}")
            for g in plan.gaps
        ]
    if plan.open_questions:
        lines += ["", "### Open questions for the partner"] + [f"- {q}" for q in plan.open_questions]
    if contract.certification:
        lines += ["", "### Partner certification (after merge)"] + [f"- [ ] {c}" for c in contract.certification]
    lines += ["", "_Opened by the ERP Integrator. The pull request that closes this issue carries the code._"]
    return "\n".join(lines)


def _pr_body(request: OnboardingRequest, plan: BuildPlan, verdict: PanelVerdict, files: dict[str, str], issue: int) -> str:
    code = [f for a in verdict.artifacts for f in a.files]
    tests = sum(len(a.tests) for a in verdict.artifacts)
    blocking = [(n, f) for n in verdict.transcript for f in n.findings if f.blocking]
    lines = [
        f"Closes #{issue}",
        "",
        f"The {request.partner_name} adapter, generated by the ERP Integrator on the CRONUS adapter template. "
        "**Draft until the integration engineer approves the merge in the agent's chat.**",
        "",
        f"- `partners/{request.partner_slug}/`: {len(files)} files; the builders wrote {len(code)} of them "
        f"({sum(f.content.count(chr(10)) + 1 for f in code)} lines, {tests} tests).",
        "- `integration.yaml`: field mappings, gaps, the engineer's decisions and the review record.",
        "- Business Central names were checked against the live schema; no invented fields.",
        "",
        "### Work packages",
    ]
    lines += [f"- `{p.id}` {', '.join(f'`{o}`' for o in p.operation_ids)}: {p.summary}" for p in plan.packages]
    lines += ["", f"### Review panel: {verdict.verdict} after {verdict.rounds} round(s)"]
    lines += [
        f"- R{n.round} `{n.reviewer}`: `{f.file}`: {f.issue}" + (f" _({f.standard})_" if f.standard else "")
        for n, f in blocking[:10]
    ]
    if len(blocking) > 10:
        lines.append(f"- ...and {len(blocking) - 10} more; all are in `integration.yaml`.")
    lines += [f"- Author: {r}" for r in verdict.author_replies[:6]]
    problems = [p for a in verdict.artifacts for p in a.problems]
    if problems:
        lines += ["", "### Code checks still failing"] + [f"- {p}" for p in problems]
    lines += [
        "",
        "### Checks",
        "`partner-ci` runs pytest (coverage of at least 85%) and gitleaks. The agent never runs this code; CI does.",
    ]
    return "\n".join(lines)


_LOG_TIME = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z\s?")
# pytest's summary lines are "FAILED tests/x.py::name" / "ERROR tests/x.py::name"; captured log lines
# ("ERROR    adapter.errors:errors.py:87 ...") are not failures.
_FAILURE_LINE = re.compile(r"^((FAILED|ERROR) \S+::|E\s{2,}|.*Required test coverage.*not reached|.*leaks? found|.*WRN leaks)")


def _failure_lines(log: str, limit: int = 8) -> list[str]:
    """The lines of a CI log that say what failed: pytest's FAILED/ERROR summary, the first assertion
    lines, the coverage gate and gitleaks' verdict."""
    out: list[str] = []
    for raw in log.splitlines():
        line = _LOG_TIME.sub("", raw).rstrip()
        if _FAILURE_LINE.match(line) and line not in out:
            out.append(line[:300])
    summary = [l for l in out if not l.startswith("E ")]
    return (summary or out)[:limit]


class TestMonitor(Executor):
    """Waits for the partner-ci checks on the PR, then reports them. Failures become deviations, with
    the failing lines from the job log, for the engineer at the merge gate. Read-only GitHub access."""

    @handler
    async def watch(self, pr: PullRequestRef, ctx: WorkflowContext[TestReport, str]) -> None:
        started = time.monotonic()
        try:
            async with github("test_monitor") as gh:
                runs = await self._wait(gh, pr, ctx, started)
                head_sha = await gh.head_sha(pr.number)  # what CI just tested; release merges only this
                checks: list[CheckResult] = []
                deviations: list[str] = []
                for name in CI_CHECKS:
                    run = runs.get(name)
                    if run is None or run.status != "completed":
                        checks.append(CheckResult(name=name, conclusion="pending", summary="Still running.", url=run.url if run else ""))
                        continue
                    checks.append(CheckResult(name=name, conclusion=run.conclusion or "", summary=run.summary, url=run.url))
                    if run.conclusion not in ("success", "skipped", "neutral"):
                        try:
                            lines = _failure_lines(await gh.job_log_tail(run.id))
                        except Exception as error:  # noqa: BLE001 - the log is a bonus; the conclusion is what counts
                            logger.warning("test_monitor: no log for %s: %s", name, error)
                            lines = []
                        deviations += [f"`{name}`: {l}" for l in lines] or [f"`{name}` {run.conclusion}: {run.url}"]
        except Exception as error:  # noqa: BLE001
            logger.exception("test_monitor failed")
            head_sha, checks, deviations = "", [], [f"Couldn't read CI ({type(error).__name__}): {error}"]

        if checks and all(c.conclusion in ("success", "skipped", "neutral") for c in checks):
            status = "passed"
        elif any(c.conclusion not in ("success", "skipped", "neutral", "pending") for c in checks):
            status = "failed"
        else:
            status = "pending"
        report = TestReport(
            status=status,
            checks=checks,
            deviations=deviations,
            seconds=round(time.monotonic() - started),
            head_sha=head_sha,
        )
        ctx.set_state(STATE_TESTS, report.model_dump(mode="json"))
        record(
            ci_status=status,
            ci_seconds=report.seconds,
            ci_failed_checks=[c.name for c in checks if c.conclusion not in ("success", "skipped", "neutral")],
            deviations=len(deviations),
        )
        await ctx.yield_output(
            f"**test_monitor**: CI **{status}** after {report.seconds:.0f}s: "
            + ", ".join(f"{c.name} {c.conclusion}" for c in checks)
            + (f". {len(deviations)} deviation(s) for the engineer" if deviations else "")
            + ".\n\n"
        )
        await ctx.send_message(report)

    @staticmethod
    async def _wait(gh, pr: PullRequestRef, ctx: WorkflowContext, started: float) -> dict:  # noqa: ANN001
        """Polls the PR's check runs until every CI check has completed, or CI_TIMEOUT_S passes.
        One progress line per change keeps the stream (and the engineer) informed."""
        last = None
        while True:
            latest: dict = {}
            for run in await gh.check_runs(pr.number):  # newest run per check name (re-runs keep old ones)
                if run.name not in latest or run.id > latest[run.name].id:
                    latest[run.name] = run
            state = tuple((n, latest[n].status, latest[n].conclusion) if n in latest else (n, "waiting", None) for n in CI_CHECKS)
            if all(s == "completed" for _, s, _ in state) or time.monotonic() - started > CI_TIMEOUT_S:
                return latest
            if state != last:
                await ctx.yield_output(
                    f"**test_monitor**: {', '.join(f'{n} {c or s}' for n, s, c in state)} "
                    f"({time.monotonic() - started:.0f}s)\n\n"
                )
                last = state
            await asyncio.sleep(CI_POLL_S)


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
        ctx.set_state(STATE_APPROVAL_REQUESTED_AT, time.time())
        record(ci_status=report.status)
        await ctx.request_info(approval, Content, request_id=request_id)

    @response_handler
    async def on_decision(
        self, original_request: Content, response: Content, ctx: WorkflowContext[MergeApproved, str]
    ) -> None:
        notes = (response.additional_properties or {}).get("notes", "")
        asked = ctx.get_state(STATE_APPROVAL_REQUESTED_AT)
        record(
            merge_approved=bool(response.approved),
            approval_wait_s=round(time.time() - asked) if isinstance(asked, (int, float)) else None,
        )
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
    mapped = sum(1 for m in plan.mappings if m.erp_field)
    lines += ["", f"**Plan**: {len(plan.mappings)} field mappings, {mapped} to verified Business Central fields."]
    lines += [
        f"- `{p.id}` {', '.join(p.operation_ids)}: {p.summary}" + (f" _({', '.join(p.standards)})_" if p.standards else "")
        for p in plan.packages
    ]
    if plan.gaps:
        lines += ["", "**Gaps** (the engineer decides):"]
        lines += [
            f"- {'**Blocking.** ' if g.blocking else ''}{g.description} "
            + (f"**Decision:** {g.decision}" if g.decision else f"Recommendation: {g.recommendation}")
            + (f" _({', '.join(g.citations)})_" if g.citations else "")
            for g in plan.gaps
        ]
    if plan.open_questions:
        lines += ["", "**Open questions:**"]
        lines += [f"- {q}" for q in plan.open_questions]
    files = [f for a in verdict.artifacts for f in a.files]
    line_count = sum(f.content.count("\n") + 1 for f in files)
    test_count = sum(len(a.tests) for a in verdict.artifacts)
    lines += [
        "",
        f"**Build**: {len(verdict.artifacts)} package(s), {len(files)} files, {line_count} lines, {test_count} tests, "
        f"on the CRONUS adapter template. Review panel **{verdict.verdict}** after {verdict.rounds} round(s).",
    ]
    blocking = [(n, f) for n in verdict.transcript for f in n.findings if f.blocking]
    lines += [
        f"- R{n.round} `{n.reviewer}` caught: `{f.file}`: {f.issue}" + (f" _({f.standard})_" if f.standard else "")
        for n, f in blocking[:8]
    ]
    if len(blocking) > 8:
        lines.append(f"- ...and {len(blocking) - 8} more blocking finding(s), all in the PR's review notes.")
    problems = [p for a in verdict.artifacts for p in a.problems]
    if problems:
        lines += ["", "**Code checks still failing:**"] + [f"- {p}" for p in problems]
    lines += [
        "",
        f"**Pull request**{' _(stub)_' if pr.stub else ''}: [#{pr.number}]({pr.url}) (draft), closes issue "
        f"[#{pr.issue_number}]({pr.issue_url}). **CI {report.status}**: "
        + ", ".join(f"[{c.name}]({c.url}) {c.conclusion}" if c.url else f"{c.name} {c.conclusion}" for c in report.checks),
    ]
    lines += [f"- {d}" for d in report.deviations]
    if report.status == "failed":
        lines += ["", "CI failed, so GitHub's branch ruleset will refuse the merge even if you approve. Recommended: **reject** with notes."]
    elif report.status == "pending":
        lines += ["", "CI hasn't finished. If you approve, GitHub merges only once the required checks pass."]
    lines += ["", "Reply **approve** to merge, or **reject** with notes."]
    return "\n".join(lines)


# --------------------------------------------------------------------------- final step


class Release(Executor):
    """After the engineer approves: marks the PR ready, squash-merges it and comments on the issue.
    The merge closes the issue, and the project board moves both to Done by itself. GitHub's branch
    ruleset (PR + green pytest and gitleaks) still applies: an approval can't merge a red build."""

    @handler
    async def release(self, approved: MergeApproved, ctx: WorkflowContext[Never, str]) -> None:
        request = OnboardingRequest.model_validate(ctx.get_state(STATE_REQUEST))
        contract = ContractSpec.model_validate(ctx.get_state(STATE_CONTRACT))
        pr = PullRequestRef.model_validate(ctx.get_state(STATE_PR))
        tested = TestReport.model_validate(ctx.get_state(STATE_TESTS)) if ctx.get_state(STATE_TESTS) else None
        notes = approved.approver_notes.strip()
        started = time.monotonic()
        try:
            async with github("release") as gh:
                await gh.mark_ready(pr.number)  # GitHub can't merge a draft
                try:
                    await gh.merge(
                        pr.number,
                        f"{request.partner_name} adapter (#{pr.number})",
                        f"Approved by the integration engineer in the ERP Integrator.{f' Notes: {notes}' if notes else ''}",
                        head_sha=tested.head_sha if tested else "",
                    )
                except Exception:
                    await gh.mark_ready(pr.number, ready=False)  # refused: back to draft, as it was
                    raise
                await gh.comment(pr.issue_number, _release_comment(request, contract, pr, notes))
        except Exception as error:  # noqa: BLE001 - e.g. the ruleset refusing a red build: report, don't retry
            logger.exception("release failed")
            record(merged=False, merge_refused=_github_reason(error)[:200])
            await ctx.yield_output(
                f"**release**: GitHub refused to merge [#{pr.number}]({pr.url}): {_github_reason(error)}\n\n"
                "The PR is back in draft; nothing reached `main`.\n\n"
            )
            return
        record(merged=True, pull_request=pr.number)
        note = ReleaseNote(
            partner=request.partner_name,
            pr_url=pr.url,
            board_status="Done",
            notifications=[f"Issue #{pr.issue_number}: partner certification checklist"],
        )
        await ctx.yield_output(
            f"**Merged**{' _(stub)_' if pr.stub else ''}: [#{pr.number}]({note.pr_url}) is on `main` "
            f"({time.monotonic() - started:.0f}s). Issue [#{pr.issue_number}]({pr.issue_url}) is closed and the board "
            f"moved it to *{note.board_status}*. Next: {request.partner_name} runs the certification scenarios "
            "listed on the issue."
            + (f"\n\nApprover notes: _{notes}_" if notes else "")
        )


def _github_reason(error: Exception) -> str:
    """The useful part of a GitHub MCP error (the framework wraps it in a tuple repr)."""
    text = " ".join(str(x) for x in getattr(error, "args", ()) if isinstance(x, str)) or str(error)
    inner = getattr(error, "inner_exception", None) or error.__cause__
    if inner is not None and str(inner) not in text:
        text = f"{text} {inner}"
    text = re.sub(r"\s*\[\]\s*$", "", text.strip())
    return re.sub(r"\s+", " ", text)[:400]


def _release_comment(request: OnboardingRequest, contract: ContractSpec, pr: PullRequestRef, notes: str) -> str:
    lines = [f"Merged in #{pr.number} after the integration engineer's approval in the ERP Integrator."]
    if notes:
        lines += ["", f"> {notes}"]
    lines += [
        "",
        f"**Next:** {request.partner_name} runs the certification scenarios from the contract "
        f"({contract.title} v{contract.version}) against the test environment; tick them off above.",
    ]
    return "\n".join(lines)
