from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ledger import post_journal
from app.models import LedgerJournal, Payment, PaymentRefund, User
from app.notifications import enqueue_email_notification


def apply_payment_refund_status(
    db: Session,
    refund: PaymentRefund,
    status: str,
    *,
    provider_refund_id: str | None = None,
    error: str | None = None,
) -> None:
    allowed_statuses = {
        "pending",
        "processed",
        "failed",
        "unknown",
        "needs_attention",
    }
    if status not in allowed_statuses:
        raise ValueError("Unsupported payment refund status")

    previous_status = refund.status
    if provider_refund_id:
        refund.provider_refund_id = provider_refund_id
    if refund.status == "processed":
        return

    payment = db.get(Payment, refund.payment_id)
    if payment is None:
        raise ValueError("Refund has no associated payment")

    refund.status = status
    refund.last_error = error[:160] if error else None
    payment.status = {
        "pending": "refund_pending",
        "processed": "refunded",
        "failed": "refund_failed",
        "unknown": "refund_unknown",
        "needs_attention": "refund_unknown",
    }[status]
    if status != previous_status:
        user = db.get(User, payment.owner_id)
        if user is not None:
            enqueue_email_notification(
                db,
                recipient=user.email,
                event_key=f"refund:{refund.id}:{status}",
                subject="PaySplit refund status update",
                body=(
                    f"Your refund of NGN {refund.amount_kobo // 100:,}."
                    f"{refund.amount_kobo % 100:02d} for payment "
                    f"{payment.provider_reference} is {status.replace('_', ' ')}."
                ),
            )

    if status == "processed":
        reference = f"payin-refund:{payment.id}"
        if not db.scalar(
            select(LedgerJournal.id).where(LedgerJournal.reference == reference)
        ):
            post_journal(
                db,
                reference=reference,
                kind="payin_refund",
                entries=[
                    {
                        "account_type": "payin_unallocated",
                        "owner_id": payment.owner_id,
                        "resource_id": payment.id,
                        "side": "debit",
                        "amount_kobo": refund.amount_kobo,
                    },
                    {
                        "account_type": "provider_clearing",
                        "owner_id": None,
                        "resource_id": None,
                        "side": "credit",
                        "amount_kobo": refund.amount_kobo,
                    },
                ],
            )
