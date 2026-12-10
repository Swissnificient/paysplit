import argparse
import asyncio
import getpass

from sqlalchemy import select

from app.config import settings
from app.database import SessionLocal
from app.integrations.paystack import PaystackClient, PaystackError
from app.models import BankTransfer
from app.transfers import apply_transfer_status


async def finalize_transfer(transfer_id: str) -> None:
    if not settings.enable_transfers:
        raise RuntimeError(
            "Transfer finalization is disabled; set ENABLE_TRANSFERS=true "
            "after reviewing the transfer"
        )
    with SessionLocal() as db:
        transfer = db.scalar(select(BankTransfer).where(BankTransfer.id == transfer_id))
        if transfer is None:
            raise RuntimeError("Transfer not found")
        if transfer.status != "otp_required" or not transfer.provider_transfer_code:
            raise RuntimeError("Transfer is not waiting for Paystack OTP")
        transfer_code = transfer.provider_transfer_code

    otp = getpass.getpass("Paystack transfer OTP: ")
    if not otp:
        raise RuntimeError("OTP cannot be empty")
    try:
        result = await PaystackClient().finalize_transfer(transfer_code, otp)
    except PaystackError as exc:
        if exc.outcome_unknown:
            with SessionLocal() as db:
                transfer = db.scalar(
                    select(BankTransfer).where(BankTransfer.id == transfer_id)
                )
                if transfer is not None:
                    transfer.status = "unknown"
                    db.commit()
        raise RuntimeError(str(exc)) from exc

    provider_status = result.get("status")
    if not isinstance(provider_status, str):
        raise RuntimeError("Paystack returned an invalid transfer status")
    with SessionLocal() as db:
        transfer = db.scalar(select(BankTransfer).where(BankTransfer.id == transfer_id))
        if transfer is None:
            raise RuntimeError("Transfer not found after Paystack finalization")
        try:
            apply_transfer_status(db, transfer, provider_status)
        except ValueError as exc:
            transfer.status = "unknown"
            db.commit()
            raise RuntimeError(
                "Paystack returned an unsupported transfer status"
            ) from exc
        db.commit()
        print(f"Transfer status: {transfer.status}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Finalize an OTP-required Paystack transfer"
    )
    parser.add_argument("--transfer-id", required=True)
    asyncio.run(finalize_transfer(parser.parse_args().transfer_id))
