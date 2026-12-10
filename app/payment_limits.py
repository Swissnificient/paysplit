from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Payment

UNVERIFIED_DAILY_PAYIN_CAP_KOBO = 60_000_000
PAYMENT_DAY_TIMEZONE = ZoneInfo("Africa/Lagos")


def payment_day_window_utc(now: datetime | None = None) -> tuple[datetime, datetime]:
    local_now = (now or datetime.now(timezone.utc)).astimezone(PAYMENT_DAY_TIMEZONE)
    local_start = datetime.combine(local_now.date(), time.min, PAYMENT_DAY_TIMEZONE)
    local_end = local_start + timedelta(days=1)
    return (
        local_start.astimezone(timezone.utc),
        local_end.astimezone(timezone.utc),
    )


def unverified_daily_payin_total_kobo(
    db: Session, owner_id: str, *, now: datetime | None = None
) -> int:
    start, end = payment_day_window_utc(now)
    total = db.scalar(
        select(func.coalesce(func.sum(Payment.amount_kobo), 0)).where(
            Payment.owner_id == owner_id,
            Payment.created_at >= start,
            Payment.created_at < end,
        )
    )
    return int(total or 0)
