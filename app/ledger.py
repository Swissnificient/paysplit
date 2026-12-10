from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.models import BankTransfer, LedgerEntry, LedgerJournal


def post_journal(
    db: Session,
    *,
    reference: str,
    kind: str,
    entries: list[dict],
) -> None:
    debits = sum(item["amount_kobo"] for item in entries if item["side"] == "debit")
    credits = sum(item["amount_kobo"] for item in entries if item["side"] == "credit")
    if not entries or debits <= 0 or debits != credits:
        raise ValueError("Ledger journal must have equal, positive debits and credits")

    journal = LedgerJournal(reference=reference, kind=kind)
    db.add(journal)
    db.flush()
    db.add_all([LedgerEntry(journal_id=journal.id, **entry) for entry in entries])
    db.flush()


def wallet_balance_kobo(db: Session, wallet_id: str) -> int:
    balance = db.scalar(
        select(
            func.coalesce(
                func.sum(
                    case(
                        (LedgerEntry.side == "credit", LedgerEntry.amount_kobo),
                        else_=-LedgerEntry.amount_kobo,
                    )
                ),
                0,
            )
        ).where(
            LedgerEntry.account_type == "wallet_balance",
            LedgerEntry.resource_id == wallet_id,
        )
    )
    return int(balance or 0)


def settle_bank_transfer(db: Session, transfer: BankTransfer) -> None:
    reference = f"transfer-settlement:{transfer.id}"
    if db.scalar(select(LedgerJournal.id).where(LedgerJournal.reference == reference)):
        return
    post_journal(
        db,
        reference=reference,
        kind="transfer_settlement",
        entries=[
            {
                "account_type": "beneficiary_payable",
                "owner_id": transfer.owner_id,
                "resource_id": transfer.beneficiary_id,
                "side": "debit",
                "amount_kobo": transfer.amount_kobo,
            },
            {
                "account_type": "provider_clearing",
                "owner_id": None,
                "resource_id": None,
                "side": "credit",
                "amount_kobo": transfer.amount_kobo,
            },
        ],
    )


def reverse_bank_transfer(db: Session, transfer: BankTransfer) -> None:
    settlement_reference = f"transfer-settlement:{transfer.id}"
    if not db.scalar(
        select(LedgerJournal.id).where(LedgerJournal.reference == settlement_reference)
    ):
        return
    reference = f"transfer-reversal:{transfer.id}"
    if db.scalar(select(LedgerJournal.id).where(LedgerJournal.reference == reference)):
        return
    post_journal(
        db,
        reference=reference,
        kind="transfer_reversal",
        entries=[
            {
                "account_type": "provider_clearing",
                "owner_id": None,
                "resource_id": None,
                "side": "debit",
                "amount_kobo": transfer.amount_kobo,
            },
            {
                "account_type": "beneficiary_payable",
                "owner_id": transfer.owner_id,
                "resource_id": transfer.beneficiary_id,
                "side": "credit",
                "amount_kobo": transfer.amount_kobo,
            },
        ],
    )
