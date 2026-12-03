"""The onboarding pipeline graph.

    intake ──┬─> product_agent ──┐
             └─> brand_agent ────┴─> mockup_planner ──┬─> mockup_worker_1 ──┐
                                                      ├─> mockup_worker_2 ──┼─> review_panel ─> human_approval ─> listing_agent
                                                      └─> mockup_worker_3 ──┘   (group chat)     (HITL pause)

Patterns: sequential, fan-out/fan-in (twice), bounded group chat, human-in-the-loop.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from agent_framework import Content, Message, WorkflowAgent, WorkflowBuilder, WorkflowEvent

from .nodes import (
    BrandAgent,
    HumanApproval,
    Intake,
    ListingAgent,
    MockupPlanner,
    MockupWorker,
    ProductAgent,
    ReviewPanel,
)

# Stable name: the hosting layer keys workflow checkpoints by it. Bump the suffix when the
# graph changes shape so old checkpoints aren't restored into a different graph.
WORKFLOW_NAME = "northwind-onboarding-v1"
WORKFLOW_DESCRIPTION = "New product onboarding: vendor SKU to approved, dev-ready listing package."
MOCKUP_WORKERS = 3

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
    product = ProductAgent("product_agent")
    brand = BrandAgent("brand_agent")
    planner = MockupPlanner("mockup_planner")
    workers = [
        MockupWorker(f"mockup_worker_{i + 1}", shard_index=i, shard_count=MOCKUP_WORKERS)
        for i in range(MOCKUP_WORKERS)
    ]
    panel = ReviewPanel("review_panel")
    approval = HumanApproval("human_approval")
    listing = ListingAgent("listing_agent")

    workflow = (
        WorkflowBuilder(
            name=WORKFLOW_NAME,
            description=WORKFLOW_DESCRIPTION,
            start_executor=intake,
            output_from=[approval, listing],
        )
        .add_fan_out_edges(intake, [product, brand])
        .add_fan_in_edges([product, brand], planner)
        .add_fan_out_edges(planner, workers)
        .add_fan_in_edges(workers, panel)
        .add_edge(panel, approval)
        .add_edge(approval, listing)
        .build()
    )
    return ChatFriendlyWorkflowAgent(workflow, name=WORKFLOW_NAME, description=WORKFLOW_DESCRIPTION)
