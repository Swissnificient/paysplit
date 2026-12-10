import argparse
import asyncio
import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.integrations.paystack import PaystackClient, PaystackError
from app.models import Payment, PaymentRefund
from app.refunds import apply_payment_refund_status

logger = logging.getLogger(__name__)


async def process_refund(
    db: Session, refund: PaymentRefund, provider: PaystackClient | None = None
) -> None:
    if refund.status != "queued":
        return
    payment = db.get(Payment, refund.payment_id)
    if payment is None:
        raise ValueError("Refund has no associated payment")

    refund.status = "processing"
    db.commit()

    try:
        result = await (provider or PaystackClient()).refund_transaction(
            reference=payment.provider_reference,
            amount_kobo=refund.amount_kobo,
        )
    except PaystackError as exc:
        outcome = "unknown" if exc.outcome_unknown else "failed"
        apply_payment_refund_status(db, refund, outcome, error=str(exc))
        db.commit()
        logger.warning(
            "Paystack refund request ended as %s for payment %s", outcome, payment.id
        )
        return

    raw_status = result.get("status")
    provider_statuses = {
        "pending": "pending",
        "processed": "processed",
        "failed": "failed",
        "needs-attention": "needs_attention",
    }
    status = (
        provider_statuses.get(raw_status, "unknown")
        if isinstance(raw_status, str)
        else "unknown"
    )
    provider_amount = result.get("amount")
    if type(provider_amount) is int and provider_amount != refund.amount_kobo:
        status = "needs_attention"
    refund_id = result.get("id")
    apply_payment_refund_status(
        db,
        refund,
        status,
        provider_refund_id=str(refund_id) if refund_id is not None else None,
        error=(
            "Paystack returned an unsupported or partial refund"
            if status in ("unknown", "needs_attention")
            else None
        ),
    )
    db.commit()


async def process_queued_refunds() -> int:
    with SessionLocal() as db:
        refund_ids = list(
            db.scalars(
                select(PaymentRefund.id)
                .where(PaymentRefund.status == "queued")
                .order_by(PaymentRefund.created_at)
                .limit(50)
            )
        )
    for refund_id in refund_ids:
        with SessionLocal() as db:
            refund = db.scalar(
                select(PaymentRefund)
                .where(PaymentRefund.id == refund_id)
                .with_for_update()
            )
            if refund is not None:
                await process_refund(db, refund)
    return len(refund_ids)


async def run_worker(once: bool) -> None:
    logging.basicConfig(level=logging.INFO)
    while True:
        count = await process_queued_refunds()
        if once:
            return
        if count == 0:
            await asyncio.sleep(5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Process PaySplit payment refunds")
    parser.add_argument("--once", action="store_true")
    asyncio.run(run_worker(parser.parse_args().once))
