from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import EmailOutbox
from app.security import encrypt_secret


def enqueue_email_notification(
    db: Session,
    *,
    recipient: str,
    event_key: str,
    subject: str,
    body: str,
) -> None:
    if any(
        isinstance(message, EmailOutbox) and message.event_key == event_key
        for message in db.new
    ):
        return
    if db.scalar(select(EmailOutbox.id).where(EmailOutbox.event_key == event_key)):
        return
    db.add(
        EmailOutbox(
            recipient=recipient,
            subject=subject,
            body_encrypted=encrypt_secret(body),
            event_key=event_key,
            status="pending",
        )
    )
