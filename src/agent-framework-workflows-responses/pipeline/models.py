"""Typed messages passed between pipeline nodes.

One model per hop, so each node's contract is explicit. Every model is registered
for checkpoint deserialization: the hosting layer checkpoints the workflow between
turns (e.g. while it waits for human approval) and only restores allowlisted types.

Field descriptions double as instructions: the LLM-backed nodes use these models as
their structured-output schema.
"""

from typing import Literal

from agent_framework import register_checkpoint_type
from pydantic import BaseModel, Field

# --------------------------------------------------------------------------- intake


class OnboardingRequest(BaseModel):
    """Intake output: the partner-onboarding request, structured."""

    raw_text: str = Field(default="", description="Leave empty; filled in by code.")
    partner_name: str = Field(description="The partner's company name, e.g. 'Fabrikam Logistics'.")
    partner_slug: str = Field(description="The partner name in kebab-case, e.g. 'fabrikam-logistics'.")
    partner_type: str = Field(description="Kind of partner, e.g. '3PL', 'marketplace', 'carrier'.")
    contract_file: str = Field(
        description="File name of the partner's API contract exactly as mentioned, e.g. "
        "'fabrikam-logistics.openapi.yaml'. If none is mentioned, '<partner_slug>.openapi.yaml'."
    )
    goal: str = Field(description="One sentence: what the integration must let the partner do.")
    partner_contact: str | None = Field(default=None, description="Partner contact email, if given.")
    milestones: list[str] = Field(default_factory=list, description="Dates or deadlines mentioned, verbatim.")


# --------------------------------------------------------------------------- contract_analyst


class ContractField(BaseModel):
    name: str = Field(description="Dotted path of the field, e.g. 'shipTo.city' or 'lines[].quantity'.")
    type: str = Field(description="JSON type and format, e.g. 'string (date)', 'integer', 'array'.")
    required: bool
    notes: str = Field(default="", description="Constraints that matter: enum, pattern, max length, nullability.")


class ContractOperation(BaseModel):
    operation_id: str
    method: str
    path: str
    purpose: str = Field(description="One sentence, in the partner's terms.")
    request_fields: list[ContractField] = Field(description="Path/query/header parameters and body fields.")
    response_fields: list[ContractField]
    success_status: int
    error_statuses: list[int]
    rules: list[str] = Field(description="Behaviour the contract requires, e.g. idempotent replay, when to 409.")


class ContractSpec(BaseModel):
    """contract_analyst output: what the partner's contract requires."""

    title: str
    version: str
    direction: Literal["inbound", "outbound"] = Field(
        description="'inbound' if the partner calls our API (we host it), 'outbound' if we call theirs."
    )
    auth: str = Field(description="How requests are authenticated, including key rotation if stated.")
    operations: list[ContractOperation]
    cross_cutting: list[str] = Field(description="Requirements that apply to every operation.")
    certification: list[str] = Field(description="Partner test scenarios, as 'ID: name - expectation'.")
    ambiguities: list[str] = Field(
        description="Things the contract leaves unclear or that need a decision on our side. Be specific."
    )


# --------------------------------------------------------------------------- erp_analyst


class ErpField(BaseModel):
    name: str = Field(description="Exact API field name, copied from the action's _availableFields list.")
    type: str = Field(description="Type as listed in _availableFields, e.g. 'string/date'.")
    note: str = Field(default="", description="Why it matters for this integration.")


class ErpEntity(BaseModel):
    entity: str = Field(description="API entity set, e.g. 'salesOrders'.")
    action: str = Field(description="The MCP action you described, e.g. 'List_SalesOrders_PAG30028'.")
    purpose: str = Field(description="What the integration uses this entity for.")
    fields: list[ErpField]
    available_fields: list[str] = Field(
        default_factory=list,
        description="Leave empty; filled in by code with every field the live API exposes for this entity.",
    )


class ErpGap(BaseModel):
    need: str = Field(description="What the contract needs that the API can't do, e.g. 'store tracking numbers'.")
    table_fields: list[str] = Field(
        description="Where the data lives in Business Central tables, e.g. 'Sales Header (36).Package Tracking No.'."
    )
    evidence: str = Field(description="Which tool calls showed the gap.")


class ErpContext(BaseModel):
    """erp_analyst output: the live Business Central schema the integration touches."""

    entities: list[ErpEntity]
    gaps: list[ErpGap]
    observations: list[str] = Field(description="Facts about the ERP or its data that the planner must know.")
    unverified_fields: list[str] = Field(
        default_factory=list, description="Leave empty; filled in by code with fields not found in the live schema."
    )


# --------------------------------------------------------------------------- integration_planner


class FieldMapping(BaseModel):
    operation_id: str = Field(description="The contract operation this field belongs to.")
    partner_field: str = Field(description="The contract field path, as contract_analyst wrote it, e.g. 'lines[].sku'.")
    direction: Literal["erp_to_partner", "partner_to_erp"] = Field(
        description="erp_to_partner: we read it from Business Central and send it. partner_to_erp: the partner sends "
        "it and we write it to Business Central."
    )
    erp_entity: str | None = Field(description="Entity from the ERP context, e.g. 'salesOrders'. Null for a gap.")
    erp_field: str | None = Field(
        description="Copied exactly from that entity's available_fields. Null when Business Central has no source or "
        "destination for it (a gap)."
    )
    transform: str = Field(
        default="",
        description="How the value is derived, filtered or converted, e.g. 'quantity - shippedQuantity', or the bound "
        "action that writes it, e.g. 'shipAndInvoice'. Empty if copied as is.",
    )


class WorkPackage(BaseModel):
    id: str = Field(description="'pkg-1', 'pkg-2', ...")
    operation_ids: list[str] = Field(description="Contract operations this package implements.")
    summary: str = Field(description="One sentence: what the builder writes.")
    notes: list[str] = Field(
        description="What the code must do that a builder could miss: contract rules, Business Central traps, and "
        "shared plumbing this package owns. One line each."
    )
    standards: list[str] = Field(description="doc#section anchors the builder must follow for this package.")


class PlanGap(BaseModel):
    description: str = Field(
        description="At most two sentences: what the contract needs that Business Central can't do, and why. "
        "The escalation rule goes in citations, not here."
    )
    options: list[str]
    recommendation: str
    blocking: bool = Field(description="True when CRONUS's runbook says the engineer must decide before the build.")
    citations: list[str] = Field(default_factory=list, description="doc#section anchors that support this.")
    decision: str = Field(default="", description="Leave empty; filled in by code with the engineer's decision.")


class BuildPlan(BaseModel):
    """integration_planner output: mappings, work packages, gaps and open questions."""

    partner_slug: str
    mappings: list[FieldMapping]
    packages: list[WorkPackage]
    gaps: list[PlanGap]
    open_questions: list[str] = Field(
        description="At most 6, one sentence each: still open after reading the standards, for the partner or the "
        "engineer."
    )
    citations: list[str] = Field(
        default_factory=list, description="Leave empty; filled in by code with every grounded citation."
    )
    unverified_mappings: list[str] = Field(
        default_factory=list, description="Leave empty; filled in by code with ERP fields not in the live schema."
    )
    unverified_citations: list[str] = Field(
        default_factory=list, description="Leave empty; filled in by code with citations not found in retrieved text."
    )


class EngineerDecision(BaseModel):
    """The engineer's chat reply to an escalation: intake routes it to engineer_escalation."""

    text: str


# --------------------------------------------------------------------------- builders, review, ship loop


class GeneratedFile(BaseModel):
    path: str = Field(description="Path relative to the partner folder, e.g. 'app/routes/acknowledge_order.py'.")
    content: str = Field(description="The complete file, ready to commit. No placeholders.")


class PackageCode(BaseModel):
    """builder output (LLM): one work package's code."""

    files: list[GeneratedFile]
    citations: list[str] = Field(description="doc#section anchors the code follows, copied exactly.")
    notes: list[str] = Field(
        description="At most 5, one line each: decisions the reviewers and the engineer should know about."
    )


class CodeArtifact(BaseModel):
    package_id: str
    operation_ids: list[str]
    files: list[GeneratedFile]
    tests: list[str] = Field(default_factory=list, description="Test function names.")
    citations: list[str]
    notes: list[str] = Field(default_factory=list)
    problems: list[str] = Field(default_factory=list, description="What the code checks found.")


class CodeBatch(BaseModel):
    """One builder's output (its shard of the work packages)."""

    worker_id: str
    artifacts: list[CodeArtifact]


class ReviewFinding(BaseModel):
    file: str = Field(description="Path of the file, as given.")
    issue: str = Field(description="What's wrong and what the fix is, in one or two sentences.")
    standard: str = Field(default="", description="The doc#section it breaks, if any, copied exactly.")
    blocking: bool = Field(description="True if the code must not ship without the fix.")


class ReviewerTurn(BaseModel):
    """A reviewer's turn in the review panel (LLM)."""

    verdict: Literal["APPROVED", "CHANGES_REQUESTED"] = Field(
        description="APPROVED unless at least one finding is blocking."
    )
    findings: list[ReviewFinding] = Field(description="At most 5, most important first.")
    summary: str = Field(description="One sentence.")


class AuthorTurn(BaseModel):
    """The author's turn in the review panel (LLM): fixes for the reviewers' blocking findings."""

    files: list[GeneratedFile] = Field(description="Every file you changed, complete. Leave out unchanged files.")
    replies: list[str] = Field(description="One line per blocking finding: how you fixed it, or why it's not a defect.")


class ReviewNote(BaseModel):
    round: int
    reviewer: str
    verdict: Literal["APPROVED", "CHANGES_REQUESTED"]
    notes: str
    findings: list[ReviewFinding] = Field(default_factory=list)


class PanelVerdict(BaseModel):
    """review_panel output: the group chat's final verdict and transcript."""

    verdict: Literal["APPROVED", "REJECTED"]
    rounds: int
    transcript: list[ReviewNote]
    artifacts: list[CodeArtifact]
    author_replies: list[str] = Field(default_factory=list)


class PullRequestRef(BaseModel):
    """publisher output: the draft PR in the integrations repo, and the onboarding issue it closes."""

    repo: str
    number: int
    url: str
    branch: str
    draft: bool
    issue_number: int = 0
    issue_url: str = ""
    files: int = 0
    stub: bool = Field(default=False, description="True when GITHUB_ACCESS=stub: nothing was pushed.")


class CheckResult(BaseModel):
    name: str
    conclusion: str = Field(description="GitHub's conclusion: success, failure, cancelled, timed_out, ... or pending.")
    summary: str
    url: str = ""


class TestReport(BaseModel):
    """test_monitor output: CI results for the PR."""

    status: Literal["passed", "failed", "pending"]
    checks: list[CheckResult]
    deviations: list[str]
    seconds: float = 0
    head_sha: str = Field(default="", description="The commit CI tested; release merges only this commit.")


class MergeApproved(BaseModel):
    """human_approval output when the engineer approves the merge."""

    approver_notes: str = ""


class ReleaseNote(BaseModel):
    """release output."""

    partner: str
    pr_url: str
    board_status: str
    notifications: list[str]


for _model in (
    OnboardingRequest,
    ContractField,
    ContractOperation,
    ContractSpec,
    ErpField,
    ErpEntity,
    ErpGap,
    ErpContext,
    FieldMapping,
    WorkPackage,
    PlanGap,
    BuildPlan,
    EngineerDecision,
    GeneratedFile,
    PackageCode,
    CodeArtifact,
    CodeBatch,
    ReviewFinding,
    ReviewerTurn,
    AuthorTurn,
    ReviewNote,
    PanelVerdict,
    PullRequestRef,
    CheckResult,
    TestReport,
    MergeApproved,
    ReleaseNote,
):
    register_checkpoint_type(_model)
