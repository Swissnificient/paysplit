import smtplib
import ssl
from email.message import EmailMessage

from app.config import settings


class EmailDeliveryError(Exception):
    pass


def send_smtp_email(recipient: str, subject: str, body: str) -> None:
    if not settings.smtp_host or not settings.smtp_from_email:
        raise EmailDeliveryError("SMTP_HOST and SMTP_FROM_EMAIL are required")
    if bool(settings.smtp_username) != bool(settings.smtp_password):
        raise EmailDeliveryError(
            "SMTP_USERNAME and SMTP_PASSWORD must be configured together"
        )
    if settings.smtp_starttls and settings.smtp_use_ssl:
        raise EmailDeliveryError("Use either SMTP_STARTTLS or SMTP_USE_SSL, not both")

    message = EmailMessage()
    message["From"] = settings.smtp_from_email
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(body)
    context = ssl.create_default_context()

    try:
        if settings.smtp_use_ssl:
            connection = smtplib.SMTP_SSL(
                settings.smtp_host,
                settings.smtp_port,
                timeout=15,
                context=context,
            )
        else:
            connection = smtplib.SMTP(
                settings.smtp_host, settings.smtp_port, timeout=15
            )
        with connection as smtp:
            if settings.smtp_starttls:
                smtp.starttls(context=context)
            if settings.smtp_username and settings.smtp_password:
                smtp.login(settings.smtp_username, settings.smtp_password)
            smtp.send_message(message)
    except (OSError, smtplib.SMTPException, ssl.SSLError) as exc:
        raise EmailDeliveryError("SMTP delivery failed") from exc
