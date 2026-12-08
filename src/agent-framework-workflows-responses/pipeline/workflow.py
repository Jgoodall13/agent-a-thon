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
"""

from collections.abc import Mapping, Sequence
from typing import Any

from agent_framework import Content, Message, WorkflowAgent, WorkflowBuilder, WorkflowEvent

from .nodes import (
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
WORKFLOW_NAME = "erp-integrator-v2"
WORKFLOW_DESCRIPTION = (
    "ERP Integrator: a partner's API contract in, a reviewed and tested Business Central "
    "integration out, approved by an engineer."
)
BUILDERS = 3

APPROVE_WORDS = {"approve", "approved", "yes", "y", "lgtm", "ship it", "go", "send it"}


class ChatFriendlyWorkflowAgent(WorkflowAgent):
    """WorkflowAgent that also accepts a plain chat reply to a pending approval request.

    Out of the box, a workflow paused on a request only accepts structured replies
    (function result / MCP approval response). Chat UIs that don't render approval
    requests just send text, which the base class rejects. Here, when exactly one
    approval request is pending and the turn is plain text, "approve" (and friends)
    approves it and anything else rejects it, with the text kept as notes.

    Overrides a private hook of agent-framework-core (pinned in uv.lock); re-check on upgrade.
    """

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
            return super()._extract_function_responses(input_messages, pending_requests)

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
            output_from=[intake, contract_analyst, erp_analyst, planner, escalation, approval, release],
        )
        .add_fan_out_edges(intake, [contract_analyst, erp_analyst])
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
