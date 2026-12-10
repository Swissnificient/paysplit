import argparse
import asyncio
import logging

from fastapi import HTTPException
from sqlalchemy import select

from app.database import SessionLocal
from app.integrations.email import EmailDeliveryError, send_smtp_email
from app.models import EmailOutbox
from app.security import decrypt_secret

logger = logging.getLogger(__name__)


def process_email(email_id: str) -> None:
    with SessionLocal() as db:
        message = db.scalar(
            select(EmailOutbox).where(EmailOutbox.id == email_id).with_for_update()
        )
        if message is None or message.status != "pending":
            return
        message.status = "sending"
        message.attempts += 1
        db.commit()
        try:
            body = decrypt_secret(message.body_encrypted)
            send_smtp_email(message.recipient, message.subject, body)
        except EmailDeliveryError:
            message.status = "failed"
            message.last_error = "email_delivery_failed"
            message.body_encrypted = ""
            db.commit()
            logger.error("Email delivery failed for outbox item %s", message.id)
            return
        except (HTTPException, RuntimeError):
            message.status = "failed"
            message.last_error = "email_payload_decryption_failed"
            message.body_encrypted = ""
            db.commit()
            logger.error("Email payload could not be decrypted for item %s", message.id)
            return

        message.status = "sent"
        message.last_error = None
        message.body_encrypted = ""
        db.commit()


def process_pending_emails() -> int:
    with SessionLocal() as db:
        email_ids = list(
            db.scalars(
                select(EmailOutbox.id)
                .where(EmailOutbox.status == "pending")
                .order_by(EmailOutbox.created_at)
                .limit(50)
            )
        )
    for email_id in email_ids:
        process_email(email_id)
    return len(email_ids)


async def run_worker(once: bool) -> None:
    logging.basicConfig(level=logging.INFO)
    while True:
        count = process_pending_emails()
        if once:
            return
        if count == 0:
            await asyncio.sleep(5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Process PaySplit email outbox")
    parser.add_argument("--once", action="store_true")
    asyncio.run(run_worker(parser.parse_args().once))
