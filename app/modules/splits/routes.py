from fastapi import APIRouter, Depends, Header, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_user
from app.ledger import post_journal
from app.models import (
    BankTransfer,
    Payment,
    SplitAllocation,
    SplitExecution,
    SplitRule,
    User,
)
from app.modules.splits.engine import calculate_allocations
from app.notifications import enqueue_email_notification
from app.schemas import AllocationRead, SplitExecute, SplitExecutionRead

router = APIRouter(prefix="/api/v1/splits", tags=["Splits"])


def _execution_read(db: Session, execution: SplitExecution) -> SplitExecutionRead:
    allocations = db.scalars(
        select(SplitAllocation).where(SplitAllocation.execution_id == execution.id)
    )
    return SplitExecutionRead(
        id=execution.id,
        payment_id=execution.payment_id,
        idempotency_key=execution.idempotency_key,
        status=execution.status,
        allocated_kobo=execution.allocated_kobo,
        allocations=[
            AllocationRead(
                rule_id=row.rule_id,
                destination_type=row.destination_type,
                destination_id=row.destination_id,
                amount_kobo=row.amount_kobo,
            )
            for row in allocations
        ],
        created_at=execution.created_at,
    )


@router.post(
    "/execute", response_model=SplitExecutionRead, status_code=status.HTTP_201_CREATED
)
def execute_split(
    payload: SplitExecute,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    idempotency_key: str = Header(
        alias="Idempotency-Key", min_length=8, max_length=100
    ),
):
    previous = db.scalar(
        select(SplitExecution).where(
            SplitExecution.owner_id == user.id,
            SplitExecution.idempotency_key == idempotency_key,
        )
    )
    if previous:
        if previous.payment_id != payload.payment_id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Idempotency-Key was already used for another pay-in",
            )
        return _execution_read(db, previous)

    payment = db.scalar(
        select(Payment)
        .where(
            Payment.id == payload.payment_id,
            Payment.owner_id == user.id,
            Payment.status == "success",
        )
        .with_for_update()
    )
    if payment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Successful pay-in not found"
        )
    if db.scalar(
        select(SplitExecution.id).where(SplitExecution.payment_id == payment.id)
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This pay-in already has a split execution",
        )
    if payment.remaining_kobo <= 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="No unallocated pay-in balance"
        )

    rules = list(
        db.scalars(
            select(SplitRule)
            .where(SplitRule.owner_id == user.id, SplitRule.active.is_(True))
            .order_by(SplitRule.priority, SplitRule.created_at)
        )
    )
    if (
        any(rule.destination_type == "beneficiary" for rule in rules)
        and user.kyc_status != "verified"
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Complete KYC before allocating beneficiary transfers",
        )

    try:
        allocations = calculate_allocations(payment.remaining_kobo, rules)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc

    if not allocations:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No active split rules allocate funds",
        )

    allocated_total = sum(item.amount_kobo for item in allocations)
    execution = SplitExecution(
        owner_id=user.id,
        payment_id=payment.id,
        idempotency_key=idempotency_key,
        status="planned",
        allocated_kobo=allocated_total,
    )
    db.add(execution)
    db.flush()
    for item in allocations:
        allocation = SplitAllocation(
            execution_id=execution.id,
            rule_id=item.rule_id,
            destination_type=item.destination_type,
            destination_id=item.destination_id,
            amount_kobo=item.amount_kobo,
        )
        db.add(allocation)
        db.flush()
        if item.destination_type == "beneficiary":
            db.add(
                BankTransfer(
                    owner_id=user.id,
                    split_allocation_id=allocation.id,
                    beneficiary_id=item.destination_id,
                    provider_reference=f"paysplit_{allocation.id}",
                    amount_kobo=item.amount_kobo,
                    status="queued",
                )
            )
    payment.remaining_kobo -= allocated_total
    ledger_entries = [
        {
            "account_type": "payin_unallocated",
            "owner_id": user.id,
            "resource_id": payment.id,
            "side": "debit",
            "amount_kobo": allocated_total,
        }
    ]
    ledger_entries.extend(
        {
            "account_type": (
                "wallet_balance"
                if item.destination_type == "wallet"
                else "beneficiary_payable"
            ),
            "owner_id": user.id,
            "resource_id": item.destination_id,
            "side": "credit",
            "amount_kobo": item.amount_kobo,
        }
        for item in allocations
    )
    post_journal(
        db,
        reference=f"split:{execution.id}",
        kind="split",
        entries=ledger_entries,
    )
    enqueue_email_notification(
        db,
        recipient=user.email,
        event_key=f"split:{execution.id}",
        subject="PaySplit allocation processed",
        body=(
            f"Your pay-in {payment.provider_reference} was allocated. "
            f"Total allocated: NGN {allocated_total // 100:,}."
            f"{allocated_total % 100:02d}. "
            f"View the receipt at /api/v1/payments/{payment.id}/receipt."
        ),
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        previous = db.scalar(
            select(SplitExecution).where(
                SplitExecution.owner_id == user.id,
                SplitExecution.idempotency_key == idempotency_key,
            )
        )
        if previous is None:
            previous = db.scalar(
                select(SplitExecution).where(
                    SplitExecution.payment_id == payload.payment_id
                )
            )
            if previous is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="This pay-in already has a split execution",
                )
            raise
        if previous.payment_id != payload.payment_id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Idempotency-Key was already used for another pay-in",
            )
        return _execution_read(db, previous)

    db.refresh(execution)
    return _execution_read(db, execution)


@router.get("/{execution_id}", response_model=SplitExecutionRead)
def get_split(
    execution_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    execution = db.scalar(
        select(SplitExecution).where(
            SplitExecution.id == execution_id,
            SplitExecution.owner_id == user.id,
        )
    )
    if execution is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Split execution not found"
        )
    return _execution_read(db, execution)
