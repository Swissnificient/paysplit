from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ledger import reverse_bank_transfer, settle_bank_transfer
from app.models import BankTransfer, LedgerJournal, User
from app.notifications import enqueue_email_notification

PROVIDER_TRANSFER_STATUSES = {
    "success": "success",
    "failed": "failed",
    "reversed": "reversed",
    "otp": "otp_required",
    "pending": "pending",
    "received": "pending",
    "blocked": "failed",
    "abandoned": "failed",
    "rejected": "failed",
}


def apply_transfer_status(
    db: Session,
    transfer: BankTransfer,
    provider_status: str,
    provider_code: str | None = None,
) -> None:
    status_value = PROVIDER_TRANSFER_STATUSES.get(provider_status)
    if status_value is None:
        raise ValueError("Unsupported Paystack transfer status")

    if provider_code:
        transfer.provider_transfer_code = provider_code
    previous_status = transfer.status
    if transfer.status == "reversed" and status_value != "reversed":
        return
    if status_value == "success":
        settle_bank_transfer(db, transfer)
    elif status_value == "reversed":
        reverse_bank_transfer(db, transfer)
    if status_value == "failed" and transfer.status == "success":
        return
    transfer.status = status_value
    if (
        status_value in ("success", "failed", "reversed")
        and status_value != previous_status
    ):
        user = db.get(User, transfer.owner_id)
        if user is not None:
            enqueue_email_notification(
                db,
                recipient=user.email,
                event_key=f"transfer:{transfer.id}:{status_value}",
                subject="PaySplit transfer status update",
                body=(
                    f"Your bank transfer of NGN {transfer.amount_kobo // 100:,}."
                    f"{transfer.amount_kobo % 100:02d} is {status_value}. "
                    f"Reference: {transfer.provider_reference}."
                ),
            )


def transfer_settled(db: Session, transfer: BankTransfer) -> bool:
    return (
        db.scalar(
            select(LedgerJournal.id).where(
                LedgerJournal.reference == f"transfer-settlement:{transfer.id}"
            )
        )
        is not None
    )
