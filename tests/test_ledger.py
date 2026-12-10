import pytest
from sqlalchemy import create_engine, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import Base
from app.ledger import post_journal, wallet_balance_kobo
from app.models import LedgerEntry, User, Wallet


def test_ledger_requires_balanced_entries_and_derives_wallet_balance():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)

    with Session(engine) as db:
        user = User(email="ledger@example.com", password_hash="not-a-real-hash")
        db.add(user)
        db.flush()
        wallet = Wallet(owner_id=user.id, name="Savings")
        db.add(wallet)
        db.flush()

        with pytest.raises(ValueError, match="equal, positive"):
            post_journal(
                db,
                reference="invalid-journal",
                kind="invalid",
                entries=[
                    {
                        "account_type": "provider_clearing",
                        "owner_id": None,
                        "resource_id": None,
                        "side": "debit",
                        "amount_kobo": 100,
                    }
                ],
            )

        post_journal(
            db,
            reference="payin:ledger-001",
            kind="payin",
            entries=[
                {
                    "account_type": "provider_clearing",
                    "owner_id": None,
                    "resource_id": None,
                    "side": "debit",
                    "amount_kobo": 2000,
                },
                {
                    "account_type": "payin_unallocated",
                    "owner_id": user.id,
                    "resource_id": "payment-001",
                    "side": "credit",
                    "amount_kobo": 2000,
                },
            ],
        )
        post_journal(
            db,
            reference="split:ledger-001",
            kind="split",
            entries=[
                {
                    "account_type": "payin_unallocated",
                    "owner_id": user.id,
                    "resource_id": "payment-001",
                    "side": "debit",
                    "amount_kobo": 750,
                },
                {
                    "account_type": "wallet_balance",
                    "owner_id": user.id,
                    "resource_id": wallet.id,
                    "side": "credit",
                    "amount_kobo": 750,
                },
            ],
        )
        db.commit()
        assert wallet_balance_kobo(db, wallet.id) == 750

        entry_id = db.scalar(select(LedgerEntry.id))
        with pytest.raises(IntegrityError, match="ledger records are immutable"):
            db.execute(
                update(LedgerEntry)
                .where(LedgerEntry.id == entry_id)
                .values(amount_kobo=1)
            )
        db.rollback()

    Base.metadata.drop_all(engine)
    engine.dispose()
