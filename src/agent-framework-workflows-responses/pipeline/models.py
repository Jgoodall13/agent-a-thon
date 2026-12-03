"""Typed messages passed between pipeline nodes.

One model per hop, so each node's contract is explicit. Every model is registered
for checkpoint deserialization: the hosting layer checkpoints the workflow between
turns (e.g. while it waits for human approval) and only restores allowlisted types.
"""

from typing import Literal

from agent_framework import register_checkpoint_type
from pydantic import BaseModel

LogoVariantName = Literal["light", "dark"]


class OnboardingRequest(BaseModel):
    """Intake output: free text from sales, structured."""

    raw_text: str
    client: str
    vendor: str
    sku: str


class ColorOption(BaseModel):
    name: str
    hex: str
    image_path: str


class ProductInfo(BaseModel):
    """Product Agent output: catalog data for one vendor SKU."""

    sku: str
    vendor: str
    name: str
    product_type: str
    colors: list[ColorOption]


class LogoVariant(BaseModel):
    name: LogoVariantName
    path: str


class BrandRules(BaseModel):
    """Brand Agent output: the client's logo rules, with citations into the brand guide."""

    client: str
    variants: list[LogoVariant]
    placement: str
    max_width_in: float
    clear_space_in: float
    light_garment_luminance_threshold: float
    citations: list[str]


class MockupJob(BaseModel):
    color: ColorOption
    logo_variant: LogoVariantName
    placement: str


class MockupPlan(BaseModel):
    """Mockup Planner output: one job per colorway, sent to every mockup worker."""

    request: OnboardingRequest
    product: ProductInfo
    brand: BrandRules
    jobs: list[MockupJob]


class Mockup(BaseModel):
    color: str
    logo_variant: LogoVariantName
    image_path: str
    qa_passed: bool
    qa_notes: str = ""


class MockupBatch(BaseModel):
    """One mockup worker's output (its shard of the colorways)."""

    worker_id: str
    mockups: list[Mockup]


class ReviewNote(BaseModel):
    round: int
    reviewer: str
    verdict: Literal["APPROVED", "CHANGES_REQUESTED"]
    notes: str


class PanelVerdict(BaseModel):
    """Review Panel output: the group chat's final verdict and transcript."""

    verdict: Literal["APPROVED", "REJECTED"]
    rounds: int
    transcript: list[ReviewNote]
    mockups: list[Mockup]


class HandoffApproved(BaseModel):
    """Human approval gate output when the human approves the handoff."""

    approver_notes: str = ""


class ListingPackage(BaseModel):
    """Listing Agent output: what the dev team receives."""

    client: str
    sku: str
    title: str
    description: str
    attributes: dict[str, str]
    mockup_paths: list[str]
    output_path: str


for _model in (
    OnboardingRequest,
    ColorOption,
    ProductInfo,
    LogoVariant,
    BrandRules,
    MockupJob,
    MockupPlan,
    Mockup,
    MockupBatch,
    ReviewNote,
    PanelVerdict,
    HandoffApproved,
    ListingPackage,
):
    register_checkpoint_type(_model)
