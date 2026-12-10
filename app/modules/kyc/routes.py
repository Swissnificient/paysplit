import base64
import hashlib
import hmac
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.dependencies import get_current_user
from app.integrations.smileid import SmileIDClient, SmileIDUnavailable
from app.models import KYCRecord, User
from app.notifications import enqueue_email_notification
from app.schemas import KYCStatus, KYCSubmit

router = APIRouter(prefix="/api/v1/kyc", tags=["KYC"])

PROVIDER_TO_KYC_STATUS = {
    "clear": ("verified", "verified"),
    "attention": ("review", "pending"),
    "block": ("failed", "failed"),
    "error": ("error", "not_submitted"),
}


def _read_status(user: User, record: KYCRecord | None) -> KYCStatus:
    return KYCStatus(
        status=record.status if record else user.kyc_status,
        document_type=record.document_type if record else None,
        submitted_at=record.created_at if record else None,
        verification_id=record.provider_job_id if record else None,
    )


def _image_bytes(data_url: str) -> bytes:
    return base64.b64decode(data_url.split(",", 1)[1], validate=True)


@router.get("/status", response_model=KYCStatus)
def get_status(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    record = db.scalar(
        select(KYCRecord)
        .where(KYCRecord.owner_id == user.id)
        .order_by(KYCRecord.created_at.desc())
    )
    return _read_status(user, record)


@router.post("/submit", response_model=KYCStatus, status_code=status.HTTP_202_ACCEPTED)
async def submit_kyc(
    payload: KYCSubmit,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    client = SmileIDClient()
    latest = db.scalar(
        select(KYCRecord)
        .where(KYCRecord.owner_id == user.id)
        .order_by(KYCRecord.created_at.desc())
    )
    if user.kyc_status == "verified":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This account is already KYC verified",
        )
    if latest is not None and latest.status in ("pending", "unknown"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A KYC verification is already in progress or unresolved",
        )

    record = KYCRecord(
        owner_id=user.id,
        document_type=payload.document_type,
        status="pending",
    )
    db.add(record)
    user.kyc_status = "pending"
    db.commit()
    db.refresh(record)

    try:
        job_id = await client.submit_biometric_kyc(
            kyc_record_id=record.id,
            user_id=user.id,
            document_type=payload.document_type,
            number=payload.number,
            given_names=payload.given_names,
            last_name=payload.last_name,
            email=user.email,
            selfie_image=_image_bytes(payload.selfie_image),
            liveness_images=[_image_bytes(image) for image in payload.liveness_images],
            consent=payload.consent.model_dump(mode="json"),
        )
    except SmileIDUnavailable as exc:
        record.status = "unknown" if exc.outcome_unknown else "error"
        user.kyc_status = "pending" if exc.outcome_unknown else "not_submitted"
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    record.provider_job_id = job_id
    db.commit()
    db.refresh(record)
    return _read_status(user, record)


@router.post("/webhook")
async def smileid_webhook(
    response: Response,
    db: Session = Depends(get_db),
    response_signature: str | None = Header(default=None, alias="Response-Signature"),
    response_timestamp: str | None = Header(default=None, alias="Response-Timestamp"),
    job_id: str | None = Header(default=None, alias="smileid-job-id"),
):
    if not settings.smile_id_partner_id or not settings.smile_id_api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Smile ID webhook is not configured",
        )
    if not response_signature or not response_timestamp or not job_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Smile ID webhook authentication headers",
        )

    try:
        normalized_timestamp = (
            response_timestamp[:-1] + "+00:00"
            if response_timestamp.endswith("Z")
            else response_timestamp
        )
        timestamp = datetime.fromisoformat(normalized_timestamp)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Smile ID webhook timestamp",
        ) from exc
    if timestamp.tzinfo is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Smile ID webhook timestamp",
        )
    age_seconds = abs(
        (
            datetime.now(timezone.utc) - timestamp.astimezone(timezone.utc)
        ).total_seconds()
    )
    if age_seconds > 300:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Smile ID webhook timestamp is outside the allowed window",
        )

    signed_value = f"{response_timestamp}{settings.smile_id_partner_id}sid_request"
    expected_signature = base64.b64encode(
        hmac.new(
            settings.smile_id_api_key.encode(),
            signed_value.encode(),
            hashlib.sha256,
        ).digest()
    ).decode()
    if not hmac.compare_digest(expected_signature, response_signature):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Smile ID webhook signature",
        )

    record = db.scalar(select(KYCRecord).where(KYCRecord.provider_job_id == job_id))
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Smile ID verification job not found",
        )

    try:
        provider_result = await SmileIDClient().get_verification_status(job_id)
    except SmileIDUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    if (
        provider_result.get("job_id") != job_id
        or provider_result.get("user_id") != record.owner_id
    ):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Smile ID status response does not match the submitted job",
        )

    provider_status = provider_result.get("status")
    if provider_status == "processing":
        response.status_code = status.HTTP_202_ACCEPTED
        return {"received": True, "status": "processing"}
    if provider_status not in PROVIDER_TO_KYC_STATUS:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Smile ID returned an unsupported verification status",
        )
    if record.status not in ("pending", "unknown"):
        return {"received": True, "duplicate": True}

    record_status, user_status = PROVIDER_TO_KYC_STATUS[provider_status]
    record.status = record_status
    reason = provider_result.get("reason")
    record.provider_code = reason[:20] if isinstance(reason, str) else None
    user = db.get(User, record.owner_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="KYC owner not found",
        )
    user.kyc_status = user_status
    enqueue_email_notification(
        db,
        recipient=user.email,
        event_key=f"kyc:{record.id}:{record_status}",
        subject="PaySplit identity verification update",
        body=(
            f"Your identity verification status is {record_status}. "
            "Sign in to PaySplit to review your account status."
        ),
    )
    db.commit()
    return {"received": True, "status": record_status}
