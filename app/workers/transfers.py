import argparse
import asyncio
import logging

from sqlalchemy import select

from app.config import settings
from app.database import SessionLocal
from app.integrations.paystack import PaystackClient, PaystackError
from app.models import BankTransfer, Beneficiary
from app.security import decrypt_account_number
from app.transfers import apply_transfer_status

logger = logging.getLogger(__name__)


async def process_transfer(transfer_id: str) -> None:
    if not settings.enable_transfers:
        raise RuntimeError(
            "Bank transfer processing is disabled; set ENABLE_TRANSFERS=true "
            "after configuring and verifying Paystack"
        )
    if not settings.paystack_secret_key:
        raise RuntimeError("PAYSTACK_SECRET_KEY is required for transfer processing")
    with SessionLocal() as db:
        transfer = db.scalar(
            select(BankTransfer).where(BankTransfer.id == transfer_id).with_for_update()
        )
        if transfer is None or transfer.status != "queued":
            return
        beneficiary = db.scalar(
            select(Beneficiary).where(
                Beneficiary.id == transfer.beneficiary_id,
                Beneficiary.owner_id == transfer.owner_id,
            )
        )
        if beneficiary is None:
            transfer.status = "failed"
            db.commit()
            return
        account_number = decrypt_account_number(beneficiary.account_number_encrypted)
        transfer.status = "processing"
        db.commit()

        try:
            provider = PaystackClient()
            recipient = await provider.create_transfer_recipient(
                name=beneficiary.name,
                account_number=account_number,
                bank_code=beneficiary.bank_code,
            )
        except PaystackError as exc:
            transfer.status = "recipient_unknown" if exc.outcome_unknown else "failed"
            db.commit()
            logger.warning(
                "Paystack recipient request failed for transfer %s", transfer.id
            )
            return

        recipient_code = recipient.get("recipient_code")
        if not isinstance(recipient_code, str) or not recipient_code:
            transfer.status = "recipient_unknown"
            db.commit()
            logger.warning(
                "Paystack returned no recipient code for transfer %s", transfer.id
            )
            return

        transfer.recipient_code = recipient_code
        db.commit()

        try:
            result = await provider.initiate_transfer(
                amount_kobo=transfer.amount_kobo,
                recipient_code=recipient_code,
                reference=transfer.provider_reference,
            )
        except PaystackError as exc:
            transfer.status = "unknown" if exc.outcome_unknown else "failed"
            db.commit()
            logger.warning(
                "Paystack transfer request failed for transfer %s", transfer.id
            )
            return

        provider_status = result.get("status")
        provider_code = result.get("transfer_code")
        if not isinstance(provider_status, str):
            transfer.status = "unknown"
            db.commit()
            logger.warning("Paystack returned no status for transfer %s", transfer.id)
            return
        try:
            apply_transfer_status(
                db,
                transfer,
                provider_status,
                provider_code if isinstance(provider_code, str) else None,
            )
        except ValueError:
            transfer.status = "unknown"
            db.commit()
            logger.warning(
                "Paystack returned an unsupported status for transfer %s",
                transfer.id,
            )
            return
        db.commit()


async def process_queued_transfers() -> int:
    with SessionLocal() as db:
        transfer_ids = list(
            db.scalars(
                select(BankTransfer.id)
                .where(BankTransfer.status == "queued")
                .order_by(BankTransfer.created_at)
                .limit(50)
            )
        )
    for transfer_id in transfer_ids:
        await process_transfer(transfer_id)
    return len(transfer_ids)


async def run_worker(once: bool) -> None:
    logging.basicConfig(level=logging.INFO)
    if not settings.enable_transfers:
        raise RuntimeError(
            "Bank transfer processing is disabled; set ENABLE_TRANSFERS=true "
            "after configuring and verifying Paystack"
        )
    while True:
        count = await process_queued_transfers()
        if once:
            return
        if count == 0:
            await asyncio.sleep(5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Process PaySplit bank transfers")
    parser.add_argument("--once", action="store_true")
    asyncio.run(run_worker(parser.parse_args().once))
