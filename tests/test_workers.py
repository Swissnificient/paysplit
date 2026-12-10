import asyncio

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.ledger import post_journal, wallet_balance_kobo
from app.models import (
    BankTransfer,
    Beneficiary,
    EmailOutbox,
    LedgerJournal,
    Payment,
    SplitAllocation,
    SplitExecution,
    SplitJob,
    SplitRule,
    User,
    Wallet,
)
from app.notifications import enqueue_email_notification
from app.security import decrypt_secret, encrypt_account_number, encrypt_secret


def test_email_notifications_are_encrypted_and_deduplicated(worker_db):
    with worker_db() as db:
        for _ in range(2):
            enqueue_email_notification(
                db,
                recipient="notify@example.com",
                event_key="payin:payment-123",
                subject="Payment received",
                body="A payment arrived.",
            )
        db.commit()
        messages = list(
            db.scalars(
                select(EmailOutbox).where(EmailOutbox.event_key == "payin:payment-123")
            )
        )

    assert len(messages) == 1
    assert messages[0].body_encrypted != "A payment arrived."
    assert decrypt_secret(messages[0].body_encrypted) == "A payment arrived."


def test_transfer_worker_is_disabled_by_default(monkeypatch):
    from app.workers import transfers as transfer_worker

    monkeypatch.setattr(transfer_worker.settings, "enable_transfers", False)
    with pytest.raises(RuntimeError, match="processing is disabled"):
        asyncio.run(transfer_worker.process_transfer("not-a-real-transfer"))


def test_otp_finalization_is_disabled_with_transfer_processing(monkeypatch):
    from app.config import settings
    from scripts.finalize_transfer import finalize_transfer

    monkeypatch.setattr(settings, "enable_transfers", False)
    with pytest.raises(RuntimeError, match="finalization is disabled"):
        asyncio.run(finalize_transfer("not-a-real-transfer"))


@pytest.fixture
def worker_db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    test_sessions = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    try:
        yield test_sessions
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_split_worker_processes_payin_job_once(worker_db, monkeypatch):
    from app.workers import splits as split_worker

    monkeypatch.setattr(split_worker, "SessionLocal", worker_db)
    with worker_db() as db:
        user = User(email="worker-split@example.com", password_hash="hash")
        db.add(user)
        db.flush()
        wallet = Wallet(owner_id=user.id, name="Savings")
        payment = Payment(
            owner_id=user.id,
            provider_reference="worker-payin-001",
            amount_kobo=1000,
            remaining_kobo=1000,
            currency="NGN",
            status="success",
        )
        db.add_all([wallet, payment])
        db.flush()
        rule = SplitRule(
            owner_id=user.id,
            name="Auto savings",
            kind="fixed",
            value=500,
            destination_type="wallet",
            destination_id=wallet.id,
            priority=0,
            active=True,
        )
        job = SplitJob(
            owner_id=user.id,
            payment_id=payment.id,
            idempotency_key=f"auto-{payment.id}",
            status="queued",
        )
        db.add_all([rule, job])
        post_journal(
            db,
            reference="payin:worker-payin-001",
            kind="payin",
            entries=[
                {
                    "account_type": "provider_clearing",
                    "owner_id": None,
                    "resource_id": None,
                    "side": "debit",
                    "amount_kobo": 1000,
                },
                {
                    "account_type": "payin_unallocated",
                    "owner_id": user.id,
                    "resource_id": payment.id,
                    "side": "credit",
                    "amount_kobo": 1000,
                },
            ],
        )
        db.commit()
        job_id = job.id
        wallet_id = wallet.id

    split_worker.process_split_job(job_id)
    split_worker.process_split_job(job_id)

    with worker_db() as db:
        assert db.get(SplitJob, job_id).status == "completed"
        assert wallet_balance_kobo(db, wallet_id) == 500
        assert db.scalar(select(SplitExecution.id)) is not None
        notifications = list(
            db.scalars(select(EmailOutbox).where(EmailOutbox.event_key.like("split:%")))
        )
        assert len(notifications) == 1
        assert notifications[0].recipient == "worker-split@example.com"


@pytest.mark.asyncio
async def test_transfer_worker_creates_recipient_and_posts_settlement(
    worker_db, monkeypatch
):
    from app.workers import transfers as transfer_worker

    monkeypatch.setattr(transfer_worker, "SessionLocal", worker_db)
    monkeypatch.setattr(transfer_worker.settings, "enable_transfers", True)
    with worker_db() as db:
        user = User(email="worker-transfer@example.com", password_hash="hash")
        db.add(user)
        db.flush()
        beneficiary = Beneficiary(
            owner_id=user.id,
            name="Worker recipient",
            bank_code="058",
            account_number_encrypted=encrypt_account_number("0123456789"),
        )
        payment = Payment(
            owner_id=user.id,
            provider_reference="worker-transfer-payin",
            amount_kobo=1000,
            remaining_kobo=500,
            currency="NGN",
            status="success",
        )
        db.add_all([beneficiary, payment])
        db.flush()
        rule = SplitRule(
            owner_id=user.id,
            name="Bank transfer",
            kind="fixed",
            value=500,
            destination_type="beneficiary",
            destination_id=beneficiary.id,
            priority=0,
            active=True,
        )
        db.add(rule)
        db.flush()
        execution = SplitExecution(
            owner_id=user.id,
            payment_id=payment.id,
            idempotency_key="worker-transfer-split",
            status="planned",
            allocated_kobo=500,
        )
        db.add(execution)
        db.flush()
        allocation = SplitAllocation(
            execution_id=execution.id,
            rule_id=rule.id,
            destination_type="beneficiary",
            destination_id=beneficiary.id,
            amount_kobo=500,
        )
        db.add(allocation)
        db.flush()
        transfer = BankTransfer(
            owner_id=user.id,
            split_allocation_id=allocation.id,
            beneficiary_id=beneficiary.id,
            provider_reference=f"paysplit_{allocation.id}",
            amount_kobo=500,
            status="queued",
        )
        db.add(transfer)
        db.commit()
        transfer_id = transfer.id

    class PaystackStub:
        async def create_transfer_recipient(self, *, name, account_number, bank_code):
            assert (name, account_number, bank_code) == (
                "Worker recipient",
                "0123456789",
                "058",
            )
            return {"recipient_code": "RCP_worker"}

        async def initiate_transfer(self, *, amount_kobo, recipient_code, reference):
            assert amount_kobo == 500
            assert recipient_code == "RCP_worker"
            assert reference.startswith("paysplit_")
            return {"status": "success", "transfer_code": "TRF_worker"}

    monkeypatch.setattr(transfer_worker, "PaystackClient", PaystackStub)
    await transfer_worker.process_transfer(transfer_id)

    with worker_db() as db:
        transfer = db.get(BankTransfer, transfer_id)
        assert transfer.status == "success"
        assert transfer.recipient_code == "RCP_worker"
        assert transfer.provider_transfer_code == "TRF_worker"
        assert db.scalar(
            select(LedgerJournal.id).where(
                LedgerJournal.reference == f"transfer-settlement:{transfer_id}"
            )
        )
        transfer_notice = db.scalar(
            select(EmailOutbox).where(
                EmailOutbox.event_key == f"transfer:{transfer_id}:success"
            )
        )
        assert transfer_notice is not None
        assert transfer_notice.recipient == "worker-transfer@example.com"


def test_email_worker_sends_decrypted_outbox_body(worker_db, monkeypatch):
    from app.workers import email as email_worker

    monkeypatch.setattr(email_worker, "SessionLocal", worker_db)
    sent = {}

    def send_email(recipient, subject, body):
        sent.update(recipient=recipient, subject=subject, body=body)

    monkeypatch.setattr(email_worker, "send_smtp_email", send_email)
    with worker_db() as db:
        outbox = EmailOutbox(
            recipient="reset@example.com",
            subject="Password reset",
            body_encrypted=encrypt_secret("reset link with secret token"),
            status="pending",
        )
        db.add(outbox)
        db.commit()
        outbox_id = outbox.id

    email_worker.process_email(outbox_id)

    with worker_db() as db:
        outbox = db.get(EmailOutbox, outbox_id)
        assert outbox.status == "sent"
        assert outbox.body_encrypted == ""
    assert sent == {
        "recipient": "reset@example.com",
        "subject": "Password reset",
        "body": "reset link with secret token",
    }
