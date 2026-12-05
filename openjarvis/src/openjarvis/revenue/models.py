"""Strict inputs for the first, deliberately small Revenue Mode service."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictBool, StrictInt, StringConstraints, field_validator, model_validator

Identifier = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Money = Annotated[StrictInt, Field(ge=0, le=100_000_000)]
Text = Annotated[str, Field(min_length=1, max_length=4000)]
ShortText = Annotated[str, Field(min_length=1, max_length=240)]
Mode = Literal["live", "test"]
Currency = Literal["INR"]


def _true(value: bool) -> bool:
    if value is not True:
        raise ValueError("explicit true owner acknowledgment is required")
    return value


TrueValue = Annotated[StrictBool, AfterValidator(_true)]
def _nonblank_message(value: str) -> str:
    if not value.strip():
        raise ValueError("a complete outgoing message is required")
    return value


ExactMessage = Annotated[
    str,
    StringConstraints(strip_whitespace=False, min_length=1, max_length=4000),
    AfterValidator(_nonblank_message),
]


def instant(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("offset required")
        return parsed.astimezone(timezone.utc).isoformat()
    except (TypeError, ValueError) as exc:
        raise ValueError("an ISO8601 timestamp with an explicit offset is required") from exc


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, validate_default=True)


class CustomerInput(Input):
    name: ShortText
    contact: ShortText
    source: Literal["manual", "direct"] = "manual"
    record_mode: Mode


class OpportunityInput(Input):
    customer_id: Identifier
    title: ShortText
    description: Text
    source: Literal["manual", "direct"] = "manual"
    source_ref: ShortText
    currency: Currency = "INR"
    budget_minor: Money
    estimated_expenses_minor: Money
    expense_budget_minor: Money
    estimated_minutes: Annotated[StrictInt, Field(ge=1, le=10080)]
    deadline_at: str
    language: Annotated[str, Field(min_length=1, max_length=40)] = "python"
    dependencies: list[ShortText] = Field(default_factory=list, max_length=24)
    file_count: Annotated[StrictInt, Field(ge=1, le=2000)]
    total_bytes: Annotated[StrictInt, Field(ge=1, le=16_777_216)]
    expected_test_count: Annotated[StrictInt, Field(ge=1, le=10000)]
    rights_confirmed: StrictBool = False
    confidentiality_confirmed: StrictBool = False
    record_mode: Mode

    _deadline = field_validator("deadline_at")(instant)


class Attachment(Input):
    filename: Annotated[str, Field(min_length=1, max_length=160, pattern=r"^[A-Za-z0-9][A-Za-z0-9_. -]*$")]
    sha256: Digest
    artifact_id: Digest | None = None


class ProposalAttachmentImport(Input):
    customer_id: Identifier
    record_mode: Mode
    filename: Annotated[str, Field(min_length=1, max_length=160, pattern=r"^[A-Za-z0-9][A-Za-z0-9_. -]*$")]
    sha256: Digest
    content_base64: Annotated[str, Field(min_length=4, max_length=43_692)]
    retention_hours: Annotated[StrictInt, Field(ge=1, le=168)] = 168


class Milestone(Input):
    name: ShortText
    amount_minor: Annotated[StrictInt, Field(ge=1, le=100_000_000)]


class ProposalInput(Input):
    recipient: ShortText
    job_reference: ShortText
    scope: Text
    deliverables: list[ShortText] = Field(min_length=1, max_length=12)
    amount_minor: Annotated[StrictInt, Field(ge=1, le=100_000_000)]
    currency: Currency = "INR"
    deadline_at: str
    milestones: list[Milestone] = Field(default_factory=list, max_length=12)
    application_cost_minor: Money = 0
    estimated_expenses_minor: Money
    expense_budget_minor: Money
    assumptions: list[ShortText] = Field(default_factory=list, max_length=20)
    exclusions: list[ShortText] = Field(default_factory=list, max_length=20)
    acceptance_criteria: list[ShortText] = Field(min_length=1, max_length=20)
    expected_test_count: Annotated[StrictInt, Field(ge=1, le=10000)]
    attachments: list[Attachment] = Field(default_factory=list, max_length=10)
    outgoing_message: ExactMessage

    _deadline = field_validator("deadline_at")(instant)

    @model_validator(mode="after")
    def consistent_amounts(self):
        if self.milestones and sum(item.amount_minor for item in self.milestones) != self.amount_minor:
            raise ValueError("milestones must total the exact quoted amount")
        if self.application_cost_minor > self.estimated_expenses_minor:
            raise ValueError("estimated expenses must include the application cost")
        if self.estimated_expenses_minor > self.expense_budget_minor:
            raise ValueError("estimated expenses exceed the approved expense budget")
        if self.amount_minor - self.expense_budget_minor < 50_000:
            raise ValueError("the quote must leave at least INR 500 after the entire expense budget")
        if len({item.filename for item in self.attachments}) != len(self.attachments):
            raise ValueError("attachment filenames must be unique")
        return self


class AcceptanceEvidence(Input):
    reference: ShortText
    sha256: Digest
    owner_verified: TrueValue
    accepted_payload_digest: Digest


class LedgerInput(Input):
    job_id: Identifier | None = None
    kind: Literal["agreed_value", "customer_payment", "platform_fee", "refund",
                  "infrastructure_expense", "proposal_expense", "available_funds",
                  "withdrawal", "settlement", "bank_credit"]
    amount_minor: Money
    currency: Currency = "INR"
    status: Literal["unverified", "confirmed"] = "unverified"
    occurred_at: str
    evidence_reference: Annotated[str, Field(max_length=240)] = ""
    evidence_sha256: Digest | None = None
    note: Annotated[str, Field(max_length=1000)] = ""
    record_mode: Mode
    owner_verified: StrictBool = False

    _occurred = field_validator("occurred_at")(instant)

    @model_validator(mode="after")
    def require_evidence(self):
        if self.kind != "available_funds" and self.amount_minor <= 0:
            raise ValueError("transaction amount must be positive")
        if self.status == "confirmed" and not (
            self.owner_verified and self.evidence_reference and self.evidence_sha256
        ):
            raise ValueError("confirmed records require owner-verified transaction evidence")
        if self.kind in {"agreed_value", "customer_payment", "refund"} and not self.job_id:
            raise ValueError("this record requires an accepted job")
        return self


class CommercialReview(Input):
    employment_review_confirmed: TrueValue
    contract_review_confirmed: TrueValue
    tax_review_confirmed: TrueValue
    marketplace_review_confirmed: TrueValue
    customer_data_authorized: TrueValue


class ReceiptInput(Input):
    expected_payload_digest: Digest
    outcome: Literal["confirmed", "unknown", "confirmed_not_sent"]
    provider: ShortText
    reference: ShortText
    evidence_sha256: Digest
    owner_verified: TrueValue


class DeliveryInput(Input):
    recipient: ShortText
    outgoing_message: ExactMessage
    limitations: list[ShortText] = Field(default_factory=list, max_length=20)
