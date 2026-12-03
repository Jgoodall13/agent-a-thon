"""Pipeline nodes (workflow executors).

STUB PHASE: every node returns fake but realistic data with no model calls, so the
whole graph (sequential + fan-out/fan-in + group chat + human approval) can be proven
end to end, locally and hosted. Each node gets replaced by its real implementation
one at a time. Its input/output models stay the same.
"""

import re
import uuid
from typing import Never

from agent_framework import Content, Executor, Message, WorkflowContext, handler, response_handler

from .models import (
    BrandRules,
    ColorOption,
    HandoffApproved,
    ListingPackage,
    LogoVariant,
    Mockup,
    MockupBatch,
    MockupJob,
    MockupPlan,
    OnboardingRequest,
    PanelVerdict,
    ProductInfo,
    ReviewNote,
)

# Workflow-state keys (ctx.set_state is checkpointed with the workflow).
STATE_REQUEST = "request"
STATE_PLAN = "plan"
STATE_VERDICT = "verdict"


def _last_user_text(messages: list[Message]) -> str:
    for message in reversed(messages):
        if message.role == "user" and message.text:
            return message.text.strip()
    return ""


def _luminance(hex_color: str) -> float:
    """Relative luminance (0 = black, 1 = white) of a #RRGGBB color."""
    r, g, b = (int(hex_color.lstrip("#")[i : i + 2], 16) / 255 for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


# --------------------------------------------------------------------------- sequential


class Intake(Executor):
    """Free text from sales -> structured OnboardingRequest.

    Real version: an LLM with structured output (OnboardingRequest as response_format).
    """

    @handler
    async def from_chat(self, messages: list[Message], ctx: WorkflowContext[OnboardingRequest]) -> None:
        text = _last_user_text(messages)
        sku = re.search(r"\bSKU[:#\s]*([A-Z0-9-]+)", text, re.IGNORECASE)
        client = re.search(r"\bfor\s+([A-Z][\w&]+)", text)
        vendor = re.search(r"\bfrom\s+([A-Z][\w&]+)", text)
        request = OnboardingRequest(
            raw_text=text,
            client=client.group(1) if client else "Northwind",
            vendor=vendor.group(1) if vendor else "Contoso Apparel",
            sku=(sku.group(1) if sku else "CA-PL100").upper(),
        )
        ctx.set_state(STATE_REQUEST, request.model_dump(mode="json"))
        await ctx.send_message(request)


# --------------------------------------------------------------------------- fan-out: product + brand in parallel


class ProductAgent(Executor):
    """Look up the SKU in the vendor catalog.

    Real version: agent with a catalog tool over the vendor JSON in Blob Storage.
    """

    @handler
    async def lookup(self, request: OnboardingRequest, ctx: WorkflowContext[ProductInfo]) -> None:
        palette = {
            "White": "#FFFFFF",
            "Heather Grey": "#B5B5B5",
            "Navy": "#1F2A44",
            "Kelly Green": "#2E8B57",
            "Black": "#000000",
        }
        colors = [
            ColorOption(name=name, hex=hex_, image_path=f"catalog/{request.sku}/{name.lower().replace(' ', '-')}.png")
            for name, hex_ in palette.items()
        ]
        await ctx.send_message(
            ProductInfo(
                sku=request.sku,
                vendor=request.vendor,
                name="Contoso Performance Polo",
                product_type="polo",
                colors=colors,
            )
        )


class BrandAgent(Executor):
    """Pull the client's logo rules from the brand guidelines.

    Real version: RAG agent over Azure AI Search (brand guide indexed from Blob), must cite sources.
    """

    @handler
    async def rules(self, request: OnboardingRequest, ctx: WorkflowContext[BrandRules]) -> None:
        client_slug = request.client.lower()
        await ctx.send_message(
            BrandRules(
                client=request.client,
                variants=[
                    LogoVariant(name="dark", path=f"brand/{client_slug}/logo-dark.png"),
                    LogoVariant(name="light", path=f"brand/{client_slug}/logo-light.png"),
                ],
                placement="left_chest",
                max_width_in=3.5,
                clear_space_in=0.5,
                light_garment_luminance_threshold=0.5,
                citations=[
                    f"{client_slug}-brand-guide.md#3.2 Logo color variants",
                    f"{client_slug}-brand-guide.md#4.1 Apparel placement",
                ],
            )
        )


# --------------------------------------------------------------------------- fan-in, then fan-out per colorway


class MockupPlanner(Executor):
    """Fan-in of product + brand -> one mockup job per colorway (deterministic logo-variant choice)."""

    @handler
    async def plan(self, results: list[ProductInfo | BrandRules], ctx: WorkflowContext[MockupPlan]) -> None:
        product = next(r for r in results if isinstance(r, ProductInfo))
        brand = next(r for r in results if isinstance(r, BrandRules))
        jobs = [
            MockupJob(
                color=color,
                logo_variant="dark" if _luminance(color.hex) > brand.light_garment_luminance_threshold else "light",
                placement=brand.placement,
            )
            for color in product.colors
        ]
        request = OnboardingRequest.model_validate(ctx.get_state(STATE_REQUEST))
        plan = MockupPlan(request=request, product=product, brand=brand, jobs=jobs)
        ctx.set_state(STATE_PLAN, plan.model_dump(mode="json"))
        await ctx.send_message(plan)


class MockupWorker(Executor):
    """Renders its shard of the colorways (jobs[shard_index::shard_count]).

    Fixed worker count + sharding gives a parallel fan-out over a data-dependent number of colors.
    Real version: deterministic Pillow compositing tool, optional vision-model QA.
    """

    def __init__(self, id: str, *, shard_index: int, shard_count: int) -> None:
        super().__init__(id)
        self.shard_index = shard_index
        self.shard_count = shard_count

    @handler
    async def render(self, plan: MockupPlan, ctx: WorkflowContext[MockupBatch]) -> None:
        shard = plan.jobs[self.shard_index :: self.shard_count]
        mockups = [
            Mockup(
                color=job.color.name,
                logo_variant=job.logo_variant,
                image_path=f"mockups/{plan.product.sku}/{job.color.name.lower().replace(' ', '-')}.png",
                qa_passed=True,
            )
            for job in shard
        ]
        await ctx.send_message(MockupBatch(worker_id=self.id, mockups=mockups))


# --------------------------------------------------------------------------- group chat


REVIEWERS = ("brand_compliance", "art_director", "merch")
MAX_REVIEW_ROUNDS = 3


class ReviewPanel(Executor):
    """Fan-in of all mockup batches -> bounded group chat among reviewer agents.

    Termination: APPROVED when every reviewer approves in the same round; REJECTED after
    MAX_REVIEW_ROUNDS without consensus. Real version: one LLM agent per reviewer with
    structured ReviewNote output, all reading the shared transcript.
    """

    @handler
    async def review(self, batches: list[MockupBatch], ctx: WorkflowContext[PanelVerdict]) -> None:
        mockups = sorted((m for b in batches for m in b.mockups), key=lambda m: m.color)
        transcript: list[ReviewNote] = []
        verdict = "REJECTED"
        for round_no in range(1, MAX_REVIEW_ROUNDS + 1):
            notes = [self._reviewer_turn(r, round_no, mockups, transcript) for r in REVIEWERS]
            transcript.extend(notes)
            if all(n.verdict == "APPROVED" for n in notes):
                verdict = "APPROVED"
                break
        result = PanelVerdict(verdict=verdict, rounds=round_no, transcript=transcript, mockups=mockups)
        ctx.set_state(STATE_VERDICT, result.model_dump(mode="json"))
        await ctx.send_message(result)

    @staticmethod
    def _reviewer_turn(reviewer: str, round_no: int, mockups: list[Mockup], transcript: list[ReviewNote]) -> ReviewNote:
        # Stub script: the art director pushes back once, then everyone signs off.
        if reviewer == "art_director" and round_no == 1:
            target = mockups[0].color if mockups else "first colorway"
            return ReviewNote(
                round=round_no,
                reviewer=reviewer,
                verdict="CHANGES_REQUESTED",
                notes=f"Logo sits 0.25in low on {target}; raise to standard left-chest height.",
            )
        return ReviewNote(round=round_no, reviewer=reviewer, verdict="APPROVED", notes="Looks good.")


# --------------------------------------------------------------------------- human in the loop


class HumanApproval(Executor):
    """Pauses the workflow until a human approves the handoff to the dev team.

    Emits a function_approval_request, which the Foundry hosting layer surfaces as an
    MCP-style approval request (Approve/Deny in clients that support it). Plain chat
    replies ("approve" / "reject: notes") also work, see ChatFriendlyWorkflowAgent.
    The workflow is checkpointed while it waits, so the answer can arrive on a later turn.
    """

    @handler
    async def request_approval(self, verdict: PanelVerdict, ctx: WorkflowContext[HandoffApproved, str]) -> None:
        plan = MockupPlan.model_validate(ctx.get_state(STATE_PLAN))
        await ctx.yield_output(_approval_summary(plan, verdict))

        request_id = f"approval-{uuid.uuid4().hex[:12]}"
        call = Content.from_function_call(
            call_id=request_id,
            id=request_id,
            name="handoff_to_dev_team",
            arguments={
                "client": plan.request.client,
                "sku": plan.product.sku,
                "mockups": len(verdict.mockups),
                "review_panel": f"{verdict.verdict} after {verdict.rounds} round(s)",
            },
        )
        approval = Content.from_function_approval_request(id=request_id, function_call=call)
        await ctx.request_info(approval, Content, request_id=request_id)

    @response_handler
    async def on_decision(
        self, original_request: Content, response: Content, ctx: WorkflowContext[HandoffApproved, str]
    ) -> None:
        notes = (response.additional_properties or {}).get("notes", "")
        if response.approved:
            await ctx.send_message(HandoffApproved(approver_notes=notes))
        else:
            await ctx.yield_output(
                "**Handoff rejected.** Nothing was sent to the dev team."
                + (f"\n\nYour notes: _{notes}_" if notes else "")
            )


def _approval_summary(plan: MockupPlan, verdict: PanelVerdict) -> str:
    variant_by_color = {job.color.name: job.logo_variant for job in plan.jobs}
    dark = [c for c, v in variant_by_color.items() if v == "dark"]
    light = [c for c, v in variant_by_color.items() if v == "light"]
    lines = [
        f"## {plan.request.client} × {plan.product.name} (`{plan.product.sku}`): ready for approval",
        "",
        f"**Product** ({plan.product.vendor}): {len(plan.product.colors)} colorways. "
        + ", ".join(c.name for c in plan.product.colors),
        f"**Brand rules**: dark logo on {', '.join(dark) or 'none'}; light logo on {', '.join(light) or 'none'}. "
        f"{plan.brand.placement.replace('_', ' ')}, max {plan.brand.max_width_in}in wide. "
        f"Sources: {'; '.join(plan.brand.citations)}",
        f"**Mockups**: {len(verdict.mockups)} rendered in parallel, "
        f"{sum(m.qa_passed for m in verdict.mockups)} passed QA",
        f"**Review panel**: {verdict.verdict} after {verdict.rounds} round(s)",
    ]
    lines += [
        f"- R{n.round} `{n.reviewer}`: {n.verdict.replace('_', ' ').lower()}, {n.notes}"
        for n in verdict.transcript
        if n.verdict != "APPROVED"
    ]
    lines += ["", "Reply **approve** to hand this off to the dev team, or **reject** with notes."]
    return "\n".join(lines)


# --------------------------------------------------------------------------- final step


class ListingAgent(Executor):
    """Writes the product listing and the handoff package.

    Real version: LLM writes title/description/attributes (no invented specs), then the
    JSON package + mockups are written to Blob Storage for the dev team.
    """

    @handler
    async def write_listing(self, approved: HandoffApproved, ctx: WorkflowContext[Never, str]) -> None:
        plan = MockupPlan.model_validate(ctx.get_state(STATE_PLAN))
        verdict = PanelVerdict.model_validate(ctx.get_state(STATE_VERDICT))
        package = ListingPackage(
            client=plan.request.client,
            sku=plan.product.sku,
            title=f"{plan.request.client} {plan.product.name}",
            description=(
                f"The {plan.product.name}, finished with the {plan.request.client} logo "
                f"on the {plan.brand.placement.replace('_', ' ')}. "
                f"Available in {len(plan.product.colors)} colors."
            ),
            attributes={
                "vendor": plan.product.vendor,
                "product_type": plan.product.product_type,
                "colors": ", ".join(c.name for c in plan.product.colors),
            },
            mockup_paths=[m.image_path for m in verdict.mockups],
            output_path=f"handoff/{plan.request.client.lower()}/{plan.product.sku}/package.json",
        )
        await ctx.yield_output(
            f"**Handed off to the dev team.** Package written to `{package.output_path}` (stub, no Blob write yet)."
            + (f"\n\nApprover notes: _{approved.approver_notes}_" if approved.approver_notes else "")
            + f"\n\n```json\n{package.model_dump_json(indent=2)}\n```"
        )
