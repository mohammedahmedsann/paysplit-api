from datetime import datetime
import uuid

from pydantic import BaseModel, Field, model_validator

from app.models.split import (
    DestinationType,
    RuleType,
    SplitExecutionStatus,
    SplitRunStatus,
    SplitRunTrigger,
)


class SplitRuleCreateRequest(BaseModel):
    destination_type: DestinationType
    wallet_id: uuid.UUID | None = None
    beneficiary_id: uuid.UUID | None = None
    rule_type: RuleType
    percentage_bps: int | None = Field(default=None, ge=1, le=10000)
    fixed_amount_kobo: int | None = Field(default=None, gt=0)
    priority: int = Field(default=5, ge=1, le=10)
    is_active: bool = False

    @model_validator(mode="after")
    def validate_destination_and_rule(self) -> "SplitRuleCreateRequest":
        if self.destination_type == DestinationType.WALLET:
            if not self.wallet_id or self.beneficiary_id is not None:
                raise ValueError("Wallet split rule requires wallet_id and must omit beneficiary_id.")
        elif self.destination_type == DestinationType.BENEFICIARY:
            if not self.beneficiary_id or self.wallet_id is not None:
                raise ValueError("Beneficiary split rule requires beneficiary_id and must omit wallet_id.")

        if self.rule_type == RuleType.PERCENTAGE:
            if self.percentage_bps is None or self.fixed_amount_kobo is not None:
                raise ValueError("Percentage rule requires percentage_bps (1..10000) and no fixed_amount_kobo.")
        elif self.rule_type == RuleType.FIXED:
            if self.fixed_amount_kobo is None or self.percentage_bps is not None:
                raise ValueError("Fixed rule requires fixed_amount_kobo and no percentage_bps.")
        return self


class SplitRuleUpdateRequest(BaseModel):
    rule_type: RuleType | None = None
    percentage_bps: int | None = Field(default=None, ge=1, le=10000)
    fixed_amount_kobo: int | None = Field(default=None, gt=0)
    priority: int | None = Field(default=None, ge=1, le=10)
    is_active: bool | None = None


class SplitRuleResponse(BaseModel):
    id: uuid.UUID
    destination_type: DestinationType
    wallet_id: uuid.UUID | None
    beneficiary_id: uuid.UUID | None
    rule_type: RuleType
    percentage_bps: int | None
    fixed_amount_kobo: int | None
    priority: int
    is_active: bool
    created_at: datetime


class SplitExecutionItemResponse(BaseModel):
    id: uuid.UUID
    split_rule_id: uuid.UUID
    destination_type: DestinationType
    wallet_id: uuid.UUID | None
    beneficiary_id: uuid.UUID | None
    priority_snapshot: int
    rule_type_snapshot: RuleType
    requested_amount_kobo: int
    executed_amount_kobo: int
    status: SplitExecutionStatus
    failure_reason: str | None


class SplitRunResponse(BaseModel):
    id: uuid.UUID
    trigger_type: SplitRunTrigger
    source_reference: str | None
    base_amount_kobo: int
    allocated_amount_kobo: int
    unallocated_remainder_kobo: int
    status: SplitRunStatus
    created_at: datetime
    completed_at: datetime | None
    items: list[SplitExecutionItemResponse]
