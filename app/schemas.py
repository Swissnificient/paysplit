import base64
import binascii
from datetime import datetime
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    field_validator,
    model_validator,
)


class UserCreate(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=128)


class PasswordResetRequest(BaseModel):
    email: EmailStr


class PasswordResetConfirm(BaseModel):
    token: str = Field(min_length=32, max_length=256)
    new_password: str = Field(min_length=12, max_length=128)


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    email: EmailStr
    kyc_status: str
    created_at: datetime


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class CollectionAccountCreate(BaseModel):
    first_name: str = Field(min_length=1, max_length=80)
    last_name: str = Field(min_length=1, max_length=80)
    phone: str = Field(pattern=r"^\+?[1-9]\d{7,14}$")
    preferred_bank: str = Field(default="titan-paystack", min_length=1, max_length=60)


class CollectionAccountRead(BaseModel):
    id: str
    account_name: str
    account_number: str
    bank_name: str
    currency: str
    status: str
    created_at: datetime


class WalletCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class WalletUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)


class WalletRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    currency: str
    balance_kobo: int
    created_at: datetime


class BeneficiaryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    bank_code: str = Field(pattern=r"^\d{3}$")
    account_number: str = Field(pattern=r"^\d{10}$")


class BeneficiaryUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    bank_code: str | None = Field(default=None, pattern=r"^\d{3}$")
    account_number: str | None = Field(default=None, pattern=r"^\d{10}$")

    @model_validator(mode="after")
    def require_update_value(self):
        if not any(value is not None for value in self.model_dump().values()):
            raise ValueError("At least one non-null field must be provided")
        return self


class BeneficiaryRead(BaseModel):
    id: str
    name: str
    bank_code: str
    account_number_masked: str
    created_at: datetime


class SplitRuleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    kind: Literal["fixed", "percentage"]
    value: int = Field(gt=0)
    destination_type: Literal["wallet", "beneficiary"]
    destination_id: str
    priority: int = Field(default=0, ge=0, le=10000)
    active: bool = True

    @model_validator(mode="after")
    def validate_value_units(self):
        if self.kind == "percentage" and self.value > 10000:
            raise ValueError("percentage value must be in basis points (1-10000)")
        return self


class SplitRuleUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    kind: Literal["fixed", "percentage"] | None = None
    value: int | None = Field(default=None, gt=0)
    destination_type: Literal["wallet", "beneficiary"] | None = None
    destination_id: str | None = None
    priority: int | None = Field(default=None, ge=0, le=10000)
    active: bool | None = None


class SplitRuleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    kind: str
    value: int
    destination_type: str
    destination_id: str
    priority: int
    active: bool
    created_at: datetime


def _validate_jpeg_data_url(value: str) -> str:
    prefix = "data:image/jpeg;base64,"
    if not value.startswith(prefix):
        raise ValueError("Images must be base64-encoded JPEG data URLs")
    try:
        image = base64.b64decode(value[len(prefix) :], validate=True)
    except binascii.Error as exc:
        raise ValueError("Image data must be valid base64") from exc
    if not image or len(image) > 5_000_000:
        raise ValueError("Each image must be between 1 byte and 5 MB")
    return value


class KYCConsent(BaseModel):
    granted: Literal[True]
    granted_at: datetime
    notice_language: str = Field(pattern=r"^[A-Z]{2}$")


class KYCSubmit(BaseModel):
    document_type: Literal["bvn", "nin"]
    number: str = Field(pattern=r"^\d{11}$")
    given_names: str = Field(min_length=1, max_length=120)
    last_name: str = Field(min_length=1, max_length=80)
    selfie_image: str
    liveness_images: list[str] = Field(min_length=6, max_length=8)
    consent: KYCConsent

    @field_validator("selfie_image")
    @classmethod
    def validate_selfie_format(cls, value: str) -> str:
        return _validate_jpeg_data_url(value)

    @field_validator("liveness_images")
    @classmethod
    def validate_liveness_formats(cls, values: list[str]) -> list[str]:
        return [_validate_jpeg_data_url(value) for value in values]


class KYCStatus(BaseModel):
    status: str
    document_type: str | None = None
    submitted_at: datetime | None = None
    verification_id: str | None = None


class SplitExecute(BaseModel):
    payment_id: str


class AllocationRead(BaseModel):
    rule_id: str
    destination_type: str
    destination_id: str
    amount_kobo: int


class SplitExecutionRead(BaseModel):
    id: str
    payment_id: str
    idempotency_key: str
    status: str
    allocated_kobo: int
    allocations: list[AllocationRead]
    created_at: datetime


class PaymentReceiptAllocation(BaseModel):
    destination_type: Literal["wallet", "beneficiary"]
    destination_id: str
    destination_name: str | None = None
    amount_kobo: int
    status: str


class PaymentReceiptRead(BaseModel):
    payment_id: str
    provider_reference: str
    amount_kobo: int
    remaining_kobo: int
    currency: str
    status: str
    created_at: datetime
    allocations: list[PaymentReceiptAllocation]
    refund_amount_kobo: int | None = None
    refund_status: str | None = None


class StatementItem(BaseModel):
    id: str
    kind: str
    reference: str
    amount_kobo: int
    currency: str
    status: str
    created_at: datetime
    description: str
    related_payment_id: str | None = None


class BankTransferRead(BaseModel):
    id: str
    split_allocation_id: str
    beneficiary_id: str
    provider_reference: str
    amount_kobo: int
    status: str
    created_at: datetime
    updated_at: datetime
