"""The ERP Integrator graph (plan §5).

    intake ──┬─> contract_analyst ──┐
             └─> erp_analyst ───────┴─> integration_planner ─> engineer_escalation ──┬─> builder_1 ──┐
                                                               (HITL, only if the    ├─> builder_2 ──┼─> review_panel ─> ...
                                                                plan has blocking    └─> builder_3 ──┘   (group chat)
                                                                gaps)
    ... ─> publisher ─> test_monitor ─> human_approval ─> release
                                        (HITL pause)

Patterns: sequential, fan-out/fan-in (twice), bounded group chat, human-in-the-loop (twice:
escalation of plan gaps before the build, merge approval after CI).

Builders write code on the CRONUS adapter template (pipeline/adapter.py); review_panel is a
GroupChatBuilder group chat run inside its executor (pipeline/review.py).

The escalation is conversational: the turn ends with the question and the engineer's next chat
message comes back through intake (intake -> engineer_escalation edge, EngineerDecision). The merge
gate is a request_info approval card.
"""

import logging
from collections.abc import Mapping, Sequence
from typing import Any

from agent_framework import Content, Message, WorkflowAgent, WorkflowBuilder, WorkflowEvent

from .nodes import (
    APPROVE_WORDS,
    Builder,
    ContractAnalyst,
    EngineerEscalation,
    ErpAnalyst,
    HumanApproval,
    Intake,
    IntegrationPlanner,
    Publisher,
    Release,
    ReviewPanel,
    TestMonitor,
)

# Stable name: the hosting layer keys workflow checkpoints by it. Bump the suffix when the
# graph changes shape so old checkpoints aren't restored into a different graph.
WORKFLOW_NAME = "erp-integrator-v4"  # v4 (2026-12-08): real builders and review panel
WORKFLOW_DESCRIPTION = (
    "ERP Integrator: a partner's API contract in, a reviewed and tested Business Central "
    "integration out, approved by an engineer."
)
BUILDERS = 3
logger = logging.getLogger(__name__)

STALE_APPROVAL_NOTE = (
    "That approval was for a step that's already done, so nothing changed. The run is now waiting on "
    "{names}. To answer it, reply **approve** in the chat (or **reject** with notes).\n\n"
)



class ChatFriendlyWorkflowAgent(WorkflowAgent):
    """WorkflowAgent that also accepts a plain chat reply to a pending approval request.

    Out of the box, a workflow paused on a request only accepts structured replies
    (function result / MCP approval response). Chat UIs that don't render approval
    requests just send text, which the base class rejects. Here, when exactly one
    approval request is pending and the turn is plain text, "approve" (and friends)
    approves it and anything else rejects it, with the text kept as notes.

    It also ignores an approval the workflow already consumed (a chat UI re-sending a card) and shows
    the request that is really pending instead of failing the turn.

    Overrides private hooks of agent-framework-core (pinned in uv.lock); re-check on upgrade.
    """

    _resurface_pending = False

    async def _run_core(self, input_messages, checkpoint_id, checkpoint_storage, streaming, *args, **kwargs):
        self._resurface_pending = False
        async for event in super()._run_core(input_messages, checkpoint_id, checkpoint_storage, streaming, *args, **kwargs):
            yield event
        if self._resurface_pending:  # the turn was only a stale approval: show what is really pending again
            pending = await self.workflow._runner_context.get_pending_request_info_events()
            names = ", ".join(
                f"`{e.data.function_call.name}`" for e in pending.values() if isinstance(e.data, Content) and e.data.function_call
            )
            yield WorkflowEvent(
                "output",
                STALE_APPROVAL_NOTE.format(names=names or "the next step"),
                executor_id="engineer_escalation",
            )
            for event in pending.values():
                yield event

    def _extract_function_responses(
        self,
        input_messages: Sequence[Message],
        pending_requests: Mapping[str, WorkflowEvent[Any]] | None = None,
    ) -> dict[str, Any]:
        pending_requests = pending_requests or {}
        contents = [c for m in input_messages for c in m.contents]
        is_plain_text = bool(contents) and all(c.type == "text" for c in contents)
        approvals = [
            (request_id, event.data)
            for request_id, event in pending_requests.items()
            if isinstance(event.data, Content) and event.data.type == "function_approval_request"
        ]
        if not is_plain_text or len(approvals) != 1:
            responses = super()._extract_function_responses(input_messages, pending_requests)
            # A chat UI can re-send an approval the workflow already consumed (the Foundry playground
            # does when its card stays clickable). The workflow raises on an unknown request ID and the
            # turn fails, so drop stale ones: the run then re-surfaces whatever is really pending.
            stale = [request_id for request_id in responses if request_id not in pending_requests]
            for request_id in stale:
                logger.warning("Ignoring a response for request %s: it is no longer pending.", request_id)
                del responses[request_id]
            if stale and not responses:
                self._resurface_pending = True
            return responses

        request_id, approval_request = approvals[0]
        reply = " ".join(c.text for c in contents if c.text).strip()
        approved = reply.lower().strip(" .!") in APPROVE_WORDS
        response = Content.from_function_approval_response(
            approved=approved,
            id=approval_request.id,
            function_call=approval_request.function_call,
            additional_properties={"notes": "" if approved else reply},
        )
        return {request_id: response}


def build_pipeline_agent() -> WorkflowAgent:
    intake = Intake("intake")
    contract_analyst = ContractAnalyst("contract_analyst")
    erp_analyst = ErpAnalyst("erp_analyst")
    planner = IntegrationPlanner("integration_planner")
    escalation = EngineerEscalation("engineer_escalation")
    builders = [Builder(f"builder_{i + 1}", shard_index=i, shard_count=BUILDERS) for i in range(BUILDERS)]
    panel = ReviewPanel("review_panel")
    publisher = Publisher("publisher")
    test_monitor = TestMonitor("test_monitor")
    approval = HumanApproval("human_approval")
    release = Release("release")

    workflow = (
        WorkflowBuilder(
            name=WORKFLOW_NAME,
            description=WORKFLOW_DESCRIPTION,
            start_executor=intake,
            # Nodes whose yield_output reaches the user: progress lines, the approval summary, the result.
            output_from=[
                intake, contract_analyst, erp_analyst, planner, escalation, *builders, panel,
                publisher, test_monitor, approval, release,
            ],
        )
        .add_fan_out_edges(intake, [contract_analyst, erp_analyst])
        # The engineer's reply to an escalation: intake sends an EngineerDecision, which only escalation handles.
        .add_edge(intake, escalation)
        .add_fan_in_edges([contract_analyst, erp_analyst], planner)
        .add_edge(planner, escalation)
        .add_fan_out_edges(escalation, builders)
        .add_fan_in_edges(builders, panel)
        .add_edge(panel, publisher)
        .add_edge(publisher, test_monitor)
        .add_edge(test_monitor, approval)
        .add_edge(approval, release)
        .build()
    )
    return ChatFriendlyWorkflowAgent(workflow, name=WORKFLOW_NAME, description=WORKFLOW_DESCRIPTION)
