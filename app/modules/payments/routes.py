import hashlib
import hmac
from datetime import datetime, timedelta, timezone

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.dependencies import get_current_user
from app.integrations.paystack import PaystackClient, PaystackError
from app.ledger import post_journal
from app.models import (
    BankTransfer,
    Beneficiary,
    CollectionAccount,
    Payment,
    PaymentRefund,
    SplitAllocation,
    SplitExecution,
    SplitJob,
    SplitRule,
    User,
    Wallet,
)
from app.notifications import enqueue_email_notification
from app.payment_limits import (
    UNVERIFIED_DAILY_PAYIN_CAP_KOBO,
    unverified_daily_payin_total_kobo,
)
from app.refunds import apply_payment_refund_status
from app.schemas import (
    BankTransferRead,
    CollectionAccountCreate,
    CollectionAccountRead,
    PaymentReceiptAllocation,
    PaymentReceiptRead,
    StatementItem,
)
from app.security import decrypt_account_number, encrypt_account_number
from app.transfers import apply_transfer_status

router = APIRouter(prefix="/api/v1", tags=["Payments"])


def _collection_account_read(
    account: CollectionAccount,
) -> CollectionAccountRead:
    return CollectionAccountRead(
        id=account.id,
        account_name=account.account_name,
        account_number=decrypt_account_number(account.account_number_encrypted),
        bank_name=account.bank_name,
        currency=account.currency,
        status=account.status,
        created_at=account.created_at,
    )


def _bank_transfer_read(transfer: BankTransfer) -> BankTransferRead:
    return BankTransferRead(
        id=transfer.id,
        split_allocation_id=transfer.split_allocation_id,
        beneficiary_id=transfer.beneficiary_id,
        provider_reference=transfer.provider_reference,
        amount_kobo=transfer.amount_kobo,
        status=transfer.status,
        created_at=transfer.created_at,
        updated_at=transfer.updated_at,
    )


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


@router.post(
    "/collection-accounts",
    response_model=CollectionAccountRead,
    status_code=status.HTTP_201_CREATED,
)
async def provision_collection_account(
    payload: CollectionAccountCreate,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    account = db.scalar(
        select(CollectionAccount)
        .where(CollectionAccount.owner_id == user.id)
        .with_for_update()
    )
    if account is not None and account.status == "active":
        response.status_code = status.HTTP_200_OK
        return _collection_account_read(account)
    if account is not None and account.status != "failed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Collection-account provisioning is unresolved; reconcile it "
                "with Paystack before retrying"
            ),
        )

    if account is None:
        account = CollectionAccount(
            owner_id=user.id,
            paystack_customer_code=f"pending-{user.id}",
            provider_account_id=f"pending-{user.id}",
            account_name="",
            account_number_encrypted="",
            bank_name="",
            status="provisioning",
        )
        db.add(account)
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            account = db.scalar(
                select(CollectionAccount).where(CollectionAccount.owner_id == user.id)
            )
            if account is not None and account.status == "active":
                response.status_code = status.HTTP_200_OK
                return _collection_account_read(account)
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Collection-account provisioning is already in progress",
            ) from exc
    else:
        account.status = "provisioning"
        db.commit()
    db.refresh(account)

    try:
        data = await PaystackClient().assign_dedicated_account(
            {
                "email": user.email,
                "first_name": payload.first_name.strip(),
                "last_name": payload.last_name.strip(),
                "phone": payload.phone,
                "preferred_bank": payload.preferred_bank,
                "country": "NG",
            }
        )
    except PaystackError as exc:
        account.status = "unknown" if exc.outcome_unknown else "failed"
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    customer = data.get("customer")
    bank = data.get("bank")
    customer_code = (
        customer.get("customer_code") if isinstance(customer, dict) else None
    )
    bank_name = bank.get("name") if isinstance(bank, dict) else None
    account_number = data.get("account_number")
    account_name = data.get("account_name")
    provider_account_id = data.get("id")
    currency = data.get("currency", "NGN")
    if (
        not isinstance(customer_code, str)
        or not customer_code
        or not isinstance(bank_name, str)
        or not bank_name
        or not isinstance(account_number, str)
        or not account_number.isdigit()
        or not isinstance(account_name, str)
        or not account_name
        or type(provider_account_id) not in (int, str)
        or currency != "NGN"
    ):
        account.status = "unknown"
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=(
                "Paystack returned an incomplete account; "
                "provisioning outcome is unknown"
            ),
        )

    account.paystack_customer_code = customer_code
    account.provider_account_id = str(provider_account_id)
    account.account_name = account_name
    account.account_number_encrypted = encrypt_account_number(account_number)
    account.bank_name = bank_name
    account.currency = currency
    account.status = "active"
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=(
                "Paystack account assignment could not be saved; reconcile the "
                "account before retrying"
            ),
        ) from exc
    db.refresh(account)
    response.status_code = status.HTTP_201_CREATED
    return _collection_account_read(account)


@router.get("/collection-accounts", response_model=CollectionAccountRead)
def get_collection_account(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    account = db.scalar(
        select(CollectionAccount).where(CollectionAccount.owner_id == user.id)
    )
    if account is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Collection account not found",
        )
    if account.status != "active":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Collection-account provisioning is not complete; "
                "reconcile the account before using it"
            ),
        )
    return _collection_account_read(account)


@router.get("/payments")
def list_payments(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    payments = db.scalars(
        select(Payment)
        .where(Payment.owner_id == user.id)
        .order_by(Payment.created_at.desc())
    )
    return [
        {
            "id": item.id,
            "provider_reference": item.provider_reference,
            "amount_kobo": item.amount_kobo,
            "remaining_kobo": item.remaining_kobo,
            "currency": item.currency,
            "status": item.status,
            "created_at": item.created_at,
        }
        for item in payments
    ]


@router.get("/payments/{payment_id}/receipt", response_model=PaymentReceiptRead)
def get_payment_receipt(
    payment_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    payment = db.scalar(
        select(Payment).where(
            Payment.id == payment_id,
            Payment.owner_id == user.id,
        )
    )
    if payment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Payment receipt not found"
        )

    allocations = db.execute(
        select(SplitAllocation, SplitExecution)
        .join(SplitExecution, SplitAllocation.execution_id == SplitExecution.id)
        .where(
            SplitExecution.payment_id == payment.id,
            SplitExecution.owner_id == user.id,
        )
        .order_by(SplitAllocation.id)
    ).all()
    transfer_ids = [allocation.id for allocation, _ in allocations]
    transfers = (
        {
            transfer.split_allocation_id: transfer
            for transfer in db.scalars(
                select(BankTransfer).where(
                    BankTransfer.split_allocation_id.in_(transfer_ids)
                )
            )
        }
        if transfer_ids
        else {}
    )

    receipt_allocations = []
    for allocation, _ in allocations:
        if allocation.destination_type == "wallet":
            destination_name = db.scalar(
                select(Wallet.name).where(
                    Wallet.id == allocation.destination_id,
                    Wallet.owner_id == user.id,
                )
            )
            allocation_status = "credited"
        else:
            destination_name = db.scalar(
                select(Beneficiary.name).where(
                    Beneficiary.id == allocation.destination_id,
                    Beneficiary.owner_id == user.id,
                )
            )
            transfer = transfers.get(allocation.id)
            allocation_status = transfer.status if transfer else "unavailable"
        receipt_allocations.append(
            PaymentReceiptAllocation(
                destination_type=allocation.destination_type,
                destination_id=allocation.destination_id,
                destination_name=destination_name,
                amount_kobo=allocation.amount_kobo,
                status=allocation_status,
            )
        )

    refund = db.scalar(
        select(PaymentRefund).where(PaymentRefund.payment_id == payment.id)
    )
    return PaymentReceiptRead(
        payment_id=payment.id,
        provider_reference=payment.provider_reference,
        amount_kobo=payment.amount_kobo,
        remaining_kobo=payment.remaining_kobo,
        currency=payment.currency,
        status=payment.status,
        created_at=_as_utc(payment.created_at),
        allocations=receipt_allocations,
        refund_amount_kobo=refund.amount_kobo if refund else None,
        refund_status=refund.status if refund else None,
    )


@router.get("/statements", response_model=list[StatementItem])
def get_statement(
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0, le=10000),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    now = datetime.now(timezone.utc)
    if start is not None and start.tzinfo is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="start must include a timezone",
        )
    if end is not None and end.tzinfo is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="end must include a timezone",
        )
    upper = _as_utc(end) if end else now
    lower = _as_utc(start) if start else upper - timedelta(days=30)
    if upper <= lower or upper - lower > timedelta(days=366):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Statement period must be positive and no longer than 366 days",
        )

    query_limit = limit + offset
    items = []
    payments = list(
        db.scalars(
            select(Payment)
            .where(
                Payment.owner_id == user.id,
                Payment.created_at >= lower,
                Payment.created_at < upper,
            )
            .order_by(Payment.created_at.desc(), Payment.id.desc())
            .limit(query_limit)
        )
    )
    for payment in payments:
        items.append(
            StatementItem(
                id=f"payment:{payment.id}",
                kind="payin",
                reference=payment.provider_reference,
                amount_kobo=payment.amount_kobo,
                currency=payment.currency,
                status=payment.status,
                created_at=_as_utc(payment.created_at),
                description="Incoming Paystack payment",
                related_payment_id=payment.id,
            )
        )

    refunds = db.execute(
        select(PaymentRefund, Payment)
        .join(Payment, PaymentRefund.payment_id == Payment.id)
        .where(
            Payment.owner_id == user.id,
            PaymentRefund.created_at >= lower,
            PaymentRefund.created_at < upper,
        )
        .order_by(PaymentRefund.created_at.desc(), PaymentRefund.id.desc())
        .limit(query_limit)
    ).all()
    for refund, payment in refunds:
        items.append(
            StatementItem(
                id=f"refund:{refund.id}",
                kind="payin_refund",
                reference=f"refund:{payment.provider_reference}",
                amount_kobo=refund.amount_kobo,
                currency=payment.currency,
                status=refund.status,
                created_at=_as_utc(refund.created_at),
                description="Refund for incoming payment",
                related_payment_id=payment.id,
            )
        )

    allocations = db.execute(
        select(SplitAllocation, SplitExecution)
        .join(SplitExecution, SplitAllocation.execution_id == SplitExecution.id)
        .where(
            SplitExecution.owner_id == user.id,
            SplitExecution.created_at >= lower,
            SplitExecution.created_at < upper,
        )
        .order_by(
            SplitExecution.created_at.desc(),
            SplitAllocation.id.desc(),
        )
        .limit(query_limit)
    ).all()
    allocation_ids = [allocation.id for allocation, _ in allocations]
    transfers = (
        {
            transfer.split_allocation_id: transfer
            for transfer in db.scalars(
                select(BankTransfer).where(
                    BankTransfer.split_allocation_id.in_(allocation_ids)
                )
            )
        }
        if allocation_ids
        else {}
    )
    for allocation, execution in allocations:
        transfer = transfers.get(allocation.id)
        allocation_kind = (
            "wallet_credit"
            if allocation.destination_type == "wallet"
            else "beneficiary_allocation"
        )
        items.append(
            StatementItem(
                id=f"allocation:{allocation.id}",
                kind=allocation_kind,
                reference=f"split:{execution.id}",
                amount_kobo=allocation.amount_kobo,
                currency="NGN",
                status=transfer.status if transfer else "credited",
                created_at=_as_utc(execution.created_at),
                description=(
                    "Wallet allocation"
                    if allocation.destination_type == "wallet"
                    else "Beneficiary transfer allocation"
                ),
                related_payment_id=execution.payment_id,
            )
        )

    items.sort(key=lambda item: item.created_at, reverse=True)
    return items[offset : offset + limit]


@router.get("/transfers", response_model=list[BankTransferRead])
def list_transfers(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    transfers = db.scalars(
        select(BankTransfer)
        .where(BankTransfer.owner_id == user.id)
        .order_by(BankTransfer.created_at.desc())
    )
    return [_bank_transfer_read(transfer) for transfer in transfers]


@router.get("/transfers/{transfer_id}", response_model=BankTransferRead)
def get_transfer(
    transfer_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    transfer = db.scalar(
        select(BankTransfer).where(
            BankTransfer.id == transfer_id, BankTransfer.owner_id == user.id
        )
    )
    if transfer is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Transfer not found"
        )
    return _bank_transfer_read(transfer)


@router.post("/transfers/{transfer_id}/reconcile", response_model=BankTransferRead)
async def reconcile_transfer(
    transfer_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    transfer = db.scalar(
        select(BankTransfer).where(
            BankTransfer.id == transfer_id, BankTransfer.owner_id == user.id
        )
    )
    if transfer is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Transfer not found"
        )
    if transfer.status not in (
        "processing",
        "pending",
        "otp_required",
        "unknown",
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This transfer is not eligible for reconciliation",
        )
    try:
        result = await PaystackClient().verify_transfer(transfer.provider_reference)
    except PaystackError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)
        ) from exc
    if result.get("reference") != transfer.provider_reference:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Paystack returned a different transfer reference",
        )
    provider_status = result.get("status")
    if not isinstance(provider_status, str):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Paystack returned an invalid transfer status",
        )
    provider_code = result.get("transfer_code")
    try:
        apply_transfer_status(
            db,
            transfer,
            provider_status,
            provider_code if isinstance(provider_code, str) else None,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Paystack returned an unsupported transfer status",
        ) from exc
    db.commit()
    db.refresh(transfer)
    return _bank_transfer_read(transfer)


@router.post("/webhooks/paystack")
async def paystack_webhook(
    request: Request,
    db: Session = Depends(get_db),
    paystack_signature: str | None = Header(default=None, alias="x-paystack-signature"),
):
    if not settings.paystack_secret_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Paystack webhook is not configured",
        )
    body = await request.body()
    expected = hmac.new(
        settings.paystack_secret_key.encode(), body, hashlib.sha512
    ).hexdigest()
    if not paystack_signature or not hmac.compare_digest(expected, paystack_signature):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Paystack signature",
        )

    try:
        event = await request.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid webhook JSON"
        ) from exc
    if not isinstance(event, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid webhook JSON"
        )

    refund_event_statuses = {
        "refund.pending": "pending",
        "refund.processed": "processed",
        "refund.failed": "failed",
        "refund.needs-attention": "needs_attention",
    }
    refund_event_status = refund_event_statuses.get(event.get("event"))
    if refund_event_status is not None:
        data = event.get("data")
        if not isinstance(data, dict):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Invalid Paystack refund event",
            )
        refund_id = data.get("id")
        transaction = data.get("transaction")
        transaction_reference = (
            transaction.get("reference")
            if isinstance(transaction, dict)
            else transaction
            if isinstance(transaction, str)
            else None
        )
        if not isinstance(transaction_reference, str):
            transaction_reference = data.get("transaction_reference")
        refund = None
        if isinstance(refund_id, (int, str)) and not isinstance(refund_id, bool):
            refund = db.scalar(
                select(PaymentRefund).where(
                    PaymentRefund.provider_refund_id == str(refund_id)
                )
            )
        if refund is None and isinstance(transaction_reference, str):
            refund = db.scalar(
                select(PaymentRefund)
                .join(Payment, PaymentRefund.payment_id == Payment.id)
                .where(Payment.provider_reference == transaction_reference)
            )
        if refund is None:
            return {"received": True, "ignored": True}
        refund_amount = data.get("amount")
        refund_error = None
        if (
            refund_event_status == "processed"
            and type(refund_amount) is int
            and refund_amount != refund.amount_kobo
        ):
            refund_event_status = "needs_attention"
            refund_error = "Paystack refund amount did not match the requested amount"
        elif refund_event_status == "failed":
            refund_error = "Paystack reported that the refund failed"
        elif refund_event_status == "needs_attention":
            refund_error = "Paystack requires manual refund review"
        apply_payment_refund_status(
            db,
            refund,
            refund_event_status,
            provider_refund_id=(
                str(refund_id)
                if isinstance(refund_id, (int, str)) and not isinstance(refund_id, bool)
                else None
            ),
            error=refund_error,
        )
        db.commit()
        return {"received": True, "refund_id": refund.id}

    transfer_event_status = {
        "transfer.success": "success",
        "transfer.failed": "failed",
        "transfer.reversed": "reversed",
    }.get(event.get("event"))
    if transfer_event_status is not None:
        data = event.get("data")
        reference = data.get("reference") if isinstance(data, dict) else None
        if not isinstance(reference, str) or not reference:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Invalid Paystack transfer event",
            )
        transfer = db.scalar(
            select(BankTransfer).where(BankTransfer.provider_reference == reference)
        )
        if transfer is None:
            return {"received": True, "ignored": True}
        provider_code = data.get("transfer_code")
        apply_transfer_status(
            db,
            transfer,
            transfer_event_status,
            provider_code if isinstance(provider_code, str) else None,
        )
        db.commit()
        return {"received": True, "transfer_id": transfer.id}

    if event.get("event") != "charge.success":
        return {"received": True, "ignored": True}

    data = event.get("data") or {}
    if not isinstance(data, dict):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid webhook data",
        )
    metadata = data.get("metadata") or {}
    if not isinstance(metadata, dict):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid webhook metadata",
        )
    reference = data.get("reference")
    amount = data.get("amount")
    customer = data.get("customer")
    customer_code = (
        customer.get("customer_code") if isinstance(customer, dict) else None
    )
    collection_account = (
        db.scalar(
            select(CollectionAccount).where(
                CollectionAccount.paystack_customer_code == customer_code,
                CollectionAccount.status == "active",
            )
        )
        if isinstance(customer_code, str)
        else None
    )
    owner_id = metadata.get("user_id")
    if isinstance(customer_code, str):
        user = (
            db.get(User, collection_account.owner_id)
            if collection_account is not None
            else None
        )
    else:
        user = db.get(User, owner_id) if isinstance(owner_id, str) else None
    if (
        not isinstance(reference, str)
        or not reference
        or len(reference) > 100
        or type(amount) is not int
        or amount <= 0
        or data.get("status") != "success"
        or data.get("currency") != "NGN"
        or user is None
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid successful pay-in event",
        )

    existing = db.scalar(select(Payment).where(Payment.provider_reference == reference))
    if existing:
        return {"received": True, "duplicate": True}

    over_daily_limit = False
    if user.kyc_status != "verified":
        user = db.scalar(
            select(User)
            .where(User.id == user.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Successful pay-in owner no longer exists",
            )
        daily_total = unverified_daily_payin_total_kobo(db, user.id)
        over_daily_limit = daily_total + amount > UNVERIFIED_DAILY_PAYIN_CAP_KOBO

    payment = Payment(
        owner_id=user.id,
        provider_reference=reference,
        amount_kobo=amount,
        remaining_kobo=amount,
        currency="NGN",
        status="refund_pending" if over_daily_limit else "success",
    )
    db.add(payment)
    db.flush()
    post_journal(
        db,
        reference=f"payin:{reference}",
        kind="payin",
        entries=[
            {
                "account_type": "provider_clearing",
                "owner_id": None,
                "resource_id": None,
                "side": "debit",
                "amount_kobo": amount,
            },
            {
                "account_type": "payin_unallocated",
                "owner_id": user.id,
                "resource_id": payment.id,
                "side": "credit",
                "amount_kobo": amount,
            },
        ],
    )
    if over_daily_limit:
        db.add(PaymentRefund(payment_id=payment.id, amount_kobo=amount))
    elif db.scalar(
        select(SplitRule.id)
        .where(SplitRule.owner_id == user.id, SplitRule.active.is_(True))
        .limit(1)
    ):
        db.add(
            SplitJob(
                owner_id=user.id,
                payment_id=payment.id,
                idempotency_key=f"auto-{payment.id}",
                status="queued",
            )
        )
    enqueue_email_notification(
        db,
        recipient=user.email,
        event_key=f"payin:{payment.id}",
        subject="PaySplit payment received",
        body=(
            f"PaySplit received NGN {amount // 100:,}.{amount % 100:02d}. "
            f"Reference: {reference}. "
            + (
                "The payment exceeded your unverified daily limit; a full refund "
                "has been queued."
                if over_daily_limit
                else f"View the receipt at /api/v1/payments/{payment.id}/receipt."
            )
        ),
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(
            select(Payment).where(Payment.provider_reference == reference)
        )
        if existing is None:
            raise
        return {"received": True, "duplicate": True}
    return {
        "received": True,
        "payment_id": payment.id,
        "refund_queued": over_daily_limit,
    }
