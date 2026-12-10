from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import (
    DDL,
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    event,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


def new_id() -> str:
    return str(uuid4())


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(
        String(254), unique=True, index=True, nullable=False
    )
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    kyc_status: Mapped[str] = mapped_column(
        String(20), default="not_submitted", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class UserSession(Base):
    __tablename__ = "user_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class PasswordResetToken(Base):
    __tablename__ = "password_reset_tokens"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class EmailOutbox(Base):
    __tablename__ = "email_outbox"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    recipient: Mapped[str] = mapped_column(String(254), nullable=False)
    subject: Mapped[str] = mapped_column(String(160), nullable=False)
    body_encrypted: Mapped[str] = mapped_column(String(8192), nullable=False)
    event_key: Mapped[str | None] = mapped_column(String(160), unique=True)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'sending', 'sent', 'failed')",
            name="email_outbox_status_valid",
        ),
    )


class Wallet(Base):
    __tablename__ = "wallets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="NGN", nullable=False)
    balance_kobo: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    __table_args__ = (
        CheckConstraint("balance_kobo >= 0", name="wallet_balance_nonnegative"),
    )


class Beneficiary(Base):
    __tablename__ = "beneficiaries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    bank_code: Mapped[str] = mapped_column(String(10), nullable=False)
    account_number_encrypted: Mapped[str] = mapped_column(String(512), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class SplitRule(Base):
    __tablename__ = "split_rules"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    kind: Mapped[str] = mapped_column(String(12), nullable=False)
    value: Mapped[int] = mapped_column(BigInteger, nullable=False)
    destination_type: Mapped[str] = mapped_column(String(12), nullable=False)
    destination_id: Mapped[str] = mapped_column(String(36), nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    active: Mapped[bool] = mapped_column(default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    __table_args__ = (
        CheckConstraint(
            "kind IN ('fixed', 'percentage')", name="split_rule_kind_valid"
        ),
        CheckConstraint("value > 0", name="split_rule_value_positive"),
        CheckConstraint(
            "destination_type IN ('wallet', 'beneficiary')",
            name="split_destination_valid",
        ),
    )


class KYCRecord(Base):
    __tablename__ = "kyc_records"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    document_type: Mapped[str] = mapped_column(String(8), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    provider_code: Mapped[str | None] = mapped_column(String(20))
    provider_job_id: Mapped[str | None] = mapped_column(String(100), unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class Payment(Base):
    __tablename__ = "payments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    provider_reference: Mapped[str] = mapped_column(
        String(100), unique=True, nullable=False
    )
    amount_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    remaining_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="NGN", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="success", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    __table_args__ = (
        CheckConstraint(
            "amount_kobo > 0 AND remaining_kobo >= 0", name="payment_amounts_valid"
        ),
    )


class PaymentRefund(Base):
    __tablename__ = "payment_refunds"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    payment_id: Mapped[str] = mapped_column(
        ForeignKey("payments.id", ondelete="RESTRICT"), nullable=False, unique=True
    )
    amount_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    provider_refund_id: Mapped[str | None] = mapped_column(String(100), unique=True)
    status: Mapped[str] = mapped_column(String(20), default="queued", nullable=False)
    last_error: Mapped[str | None] = mapped_column(String(160))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )

    __table_args__ = (
        CheckConstraint("amount_kobo > 0", name="payment_refund_amount_positive"),
        CheckConstraint(
            "status IN ('queued', 'processing', 'pending', 'processed', "
            "'failed', 'unknown', 'needs_attention')",
            name="payment_refund_status_valid",
        ),
    )


class LedgerJournal(Base):
    __tablename__ = "ledger_journals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    reference: Mapped[str] = mapped_column(String(160), unique=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    journal_id: Mapped[str] = mapped_column(
        ForeignKey("ledger_journals.id", ondelete="RESTRICT"), index=True
    )
    account_type: Mapped[str] = mapped_column(String(32), nullable=False)
    owner_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    resource_id: Mapped[str | None] = mapped_column(String(36))
    side: Mapped[str] = mapped_column(String(6), nullable=False)
    amount_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    __table_args__ = (
        CheckConstraint(
            "account_type IN ('provider_clearing', 'payin_unallocated', "
            "'wallet_balance', 'beneficiary_payable')",
            name="ledger_account_type_valid",
        ),
        CheckConstraint("side IN ('debit', 'credit')", name="ledger_side_valid"),
        CheckConstraint("amount_kobo > 0", name="ledger_amount_positive"),
    )


for _ledger_table, _table_name in (
    (LedgerJournal.__table__, "ledger_journals"),
    (LedgerEntry.__table__, "ledger_entries"),
):
    for _operation in ("UPDATE", "DELETE"):
        event.listen(
            _ledger_table,
            "after_create",
            DDL(
                f"CREATE TRIGGER IF NOT EXISTS "
                f"prevent_{_table_name}_{_operation.lower()} "
                f"BEFORE {_operation} ON {_table_name} BEGIN "
                "SELECT RAISE(ABORT, 'ledger records are immutable'); END"
            ).execute_if(dialect="sqlite"),
        )


class CollectionAccount(Base):
    __tablename__ = "collection_accounts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    paystack_customer_code: Mapped[str] = mapped_column(
        String(100), unique=True, nullable=False
    )
    provider_account_id: Mapped[str] = mapped_column(String(100), unique=True)
    account_name: Mapped[str] = mapped_column(String(160), nullable=False)
    account_number_encrypted: Mapped[str] = mapped_column(String(512), nullable=False)
    bank_name: Mapped[str] = mapped_column(String(100), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="NGN", nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), default="provisioning", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class SplitExecution(Base):
    __tablename__ = "split_executions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    payment_id: Mapped[str] = mapped_column(
        ForeignKey("payments.id"), unique=True, nullable=False
    )
    idempotency_key: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="planned", nullable=False)
    allocated_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "owner_id", "idempotency_key", name="uq_split_owner_idempotency"
        ),
        CheckConstraint("allocated_kobo >= 0", name="split_allocated_nonnegative"),
    )


class SplitJob(Base):
    __tablename__ = "split_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    payment_id: Mapped[str] = mapped_column(
        ForeignKey("payments.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    idempotency_key: Mapped[str] = mapped_column(
        String(100), unique=True, nullable=False
    )
    status: Mapped[str] = mapped_column(String(16), default="queued", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'processing', 'completed', 'failed')",
            name="split_job_status_valid",
        ),
    )


class SplitAllocation(Base):
    __tablename__ = "split_allocations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    execution_id: Mapped[str] = mapped_column(
        ForeignKey("split_executions.id", ondelete="CASCADE"), index=True
    )
    rule_id: Mapped[str] = mapped_column(ForeignKey("split_rules.id"), nullable=False)
    destination_type: Mapped[str] = mapped_column(String(12), nullable=False)
    destination_id: Mapped[str] = mapped_column(String(36), nullable=False)
    amount_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)

    __table_args__ = (
        CheckConstraint("amount_kobo > 0", name="allocation_amount_positive"),
    )


class BankTransfer(Base):
    __tablename__ = "bank_transfers"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    split_allocation_id: Mapped[str] = mapped_column(
        ForeignKey("split_allocations.id", ondelete="RESTRICT"),
        unique=True,
        nullable=False,
    )
    beneficiary_id: Mapped[str] = mapped_column(
        ForeignKey("beneficiaries.id", ondelete="RESTRICT"), nullable=False
    )
    provider_reference: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False
    )
    recipient_code: Mapped[str | None] = mapped_column(String(100))
    provider_transfer_code: Mapped[str | None] = mapped_column(String(100))
    amount_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="queued", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )

    __table_args__ = (
        CheckConstraint("amount_kobo > 0", name="bank_transfer_amount_positive"),
        CheckConstraint(
            "status IN ('queued', 'processing', 'recipient_unknown', "
            "'pending', 'otp_required', 'unknown', 'success', 'failed', "
            "'reversed', 'manual_review')",
            name="bank_transfer_status_valid",
        ),
    )
