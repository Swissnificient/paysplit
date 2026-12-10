import asyncio
from datetime import datetime, timezone

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.database import Base
from app.ledger import post_journal
from app.models import LedgerJournal, Payment, PaymentRefund, User
from app.payment_limits import payment_day_window_utc
from app.workers.refunds import process_refund


def test_payment_limit_window_uses_africa_lagos_calendar_day():
    start, end = payment_day_window_utc(
        datetime(2025, 1, 2, 0, 30, tzinfo=timezone.utc)
    )

    assert start == datetime(2025, 1, 1, 23, 0, tzinfo=timezone.utc)
    assert end == datetime(2025, 1, 2, 23, 0, tzinfo=timezone.utc)


def test_processed_refund_reverses_the_unallocated_payin_once():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)

    class PaystackStub:
        async def refund_transaction(self, *, reference, amount_kobo):
            assert reference == "refund-reference-001"
            assert amount_kobo == 5000
            return {"id": 123, "status": "processed", "amount": 5000}

    with Session(engine) as db:
        user = User(email="refund@example.com", password_hash="test")
        db.add(user)
        db.flush()
        payment = Payment(
            owner_id=user.id,
            provider_reference="refund-reference-001",
            amount_kobo=5000,
            remaining_kobo=5000,
            currency="NGN",
            status="refund_pending",
        )
        db.add(payment)
        db.flush()
        post_journal(
            db,
            reference=f"payin:{payment.provider_reference}",
            kind="payin",
            entries=[
                {
                    "account_type": "provider_clearing",
                    "owner_id": None,
                    "resource_id": None,
                    "side": "debit",
                    "amount_kobo": 5000,
                },
                {
                    "account_type": "payin_unallocated",
                    "owner_id": user.id,
                    "resource_id": payment.id,
                    "side": "credit",
                    "amount_kobo": 5000,
                },
            ],
        )
        refund = PaymentRefund(payment_id=payment.id, amount_kobo=5000)
        db.add(refund)
        db.commit()

        asyncio.run(process_refund(db, refund, PaystackStub()))
        assert payment.status == "refunded"
        assert refund.status == "processed"
        assert refund.provider_refund_id == "123"

        reversal = db.scalar(
            select(LedgerJournal).where(
                LedgerJournal.reference == f"payin-refund:{payment.id}"
            )
        )
        assert reversal is not None
        asyncio.run(process_refund(db, refund, PaystackStub()))
        assert (
            db.scalar(
                select(LedgerJournal.id).where(
                    LedgerJournal.reference == f"payin-refund:{payment.id}"
                )
            )
            == reversal.id
        )

    Base.metadata.drop_all(engine)
    engine.dispose()
