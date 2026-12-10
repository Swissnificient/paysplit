from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_user
from app.ledger import wallet_balance_kobo
from app.models import Beneficiary, SplitAllocation, SplitRule, User, Wallet
from app.schemas import (
    BeneficiaryCreate,
    BeneficiaryRead,
    BeneficiaryUpdate,
    SplitRuleCreate,
    SplitRuleRead,
    SplitRuleUpdate,
    WalletCreate,
    WalletRead,
    WalletUpdate,
)
from app.security import (
    decrypt_account_number,
    encrypt_account_number,
    mask_account_number,
)

router = APIRouter(prefix="/api/v1", tags=["Resources"])


def _wallet_read(db: Session, wallet: Wallet) -> WalletRead:
    return WalletRead(
        id=wallet.id,
        name=wallet.name,
        currency=wallet.currency,
        balance_kobo=wallet_balance_kobo(db, wallet.id),
        created_at=wallet.created_at,
    )


def _get_owned(db: Session, model, item_id: str, owner_id: str):
    item = db.scalar(
        select(model).where(model.id == item_id, model.owner_id == owner_id)
    )
    if item is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found"
        )
    return item


def _beneficiary_read(item: Beneficiary) -> BeneficiaryRead:
    account_number = decrypt_account_number(item.account_number_encrypted)
    return BeneficiaryRead(
        id=item.id,
        name=item.name,
        bank_code=item.bank_code,
        account_number_masked=mask_account_number(account_number),
        created_at=item.created_at,
    )


@router.post("/wallets", response_model=WalletRead, status_code=status.HTTP_201_CREATED)
def create_wallet(
    payload: WalletCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    wallet = Wallet(owner_id=user.id, name=payload.name.strip())
    db.add(wallet)
    db.commit()
    db.refresh(wallet)
    return _wallet_read(db, wallet)


@router.get("/wallets", response_model=list[WalletRead])
def list_wallets(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    wallets = db.scalars(
        select(Wallet).where(Wallet.owner_id == user.id).order_by(Wallet.created_at)
    )
    return [_wallet_read(db, wallet) for wallet in wallets]


@router.get("/wallets/{wallet_id}", response_model=WalletRead)
def get_wallet(
    wallet_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _wallet_read(db, _get_owned(db, Wallet, wallet_id, user.id))


@router.patch("/wallets/{wallet_id}", response_model=WalletRead)
def update_wallet(
    wallet_id: str,
    payload: WalletUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    wallet = _get_owned(db, Wallet, wallet_id, user.id)
    if payload.name is not None:
        wallet.name = payload.name.strip()
    db.commit()
    db.refresh(wallet)
    return _wallet_read(db, wallet)


@router.delete("/wallets/{wallet_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_wallet(
    wallet_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    wallet = _get_owned(db, Wallet, wallet_id, user.id)
    used = db.scalar(
        select(SplitRule.id).where(
            SplitRule.owner_id == user.id,
            SplitRule.destination_type == "wallet",
            SplitRule.destination_id == wallet.id,
        )
    )
    if used or wallet_balance_kobo(db, wallet.id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Wallet is in use or has a balance",
        )
    db.delete(wallet)
    db.commit()


@router.post(
    "/beneficiaries",
    response_model=BeneficiaryRead,
    status_code=status.HTTP_201_CREATED,
)
def create_beneficiary(
    payload: BeneficiaryCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    beneficiary = Beneficiary(
        owner_id=user.id,
        name=payload.name.strip(),
        bank_code=payload.bank_code.strip(),
        account_number_encrypted=encrypt_account_number(payload.account_number),
    )
    db.add(beneficiary)
    db.commit()
    db.refresh(beneficiary)
    return _beneficiary_read(beneficiary)


@router.get("/beneficiaries", response_model=list[BeneficiaryRead])
def list_beneficiaries(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    records = db.scalars(
        select(Beneficiary)
        .where(Beneficiary.owner_id == user.id)
        .order_by(Beneficiary.created_at)
    )
    return [_beneficiary_read(item) for item in records]


@router.get("/beneficiaries/{beneficiary_id}", response_model=BeneficiaryRead)
def get_beneficiary(
    beneficiary_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _beneficiary_read(_get_owned(db, Beneficiary, beneficiary_id, user.id))


@router.patch("/beneficiaries/{beneficiary_id}", response_model=BeneficiaryRead)
def update_beneficiary(
    beneficiary_id: str,
    payload: BeneficiaryUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    beneficiary = _get_owned(db, Beneficiary, beneficiary_id, user.id)
    if payload.name is not None:
        beneficiary.name = payload.name.strip()
    if payload.bank_code is not None:
        beneficiary.bank_code = payload.bank_code.strip()
    if payload.account_number is not None:
        beneficiary.account_number_encrypted = encrypt_account_number(
            payload.account_number
        )
    db.commit()
    db.refresh(beneficiary)
    return _beneficiary_read(beneficiary)


@router.delete(
    "/beneficiaries/{beneficiary_id}", status_code=status.HTTP_204_NO_CONTENT
)
def delete_beneficiary(
    beneficiary_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    beneficiary = _get_owned(db, Beneficiary, beneficiary_id, user.id)
    used = db.scalar(
        select(SplitRule.id).where(
            SplitRule.owner_id == user.id,
            SplitRule.destination_type == "beneficiary",
            SplitRule.destination_id == beneficiary.id,
        )
    )
    if used:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Beneficiary is used by a split rule",
        )
    db.delete(beneficiary)
    db.commit()


@router.post(
    "/split-rules", response_model=SplitRuleRead, status_code=status.HTTP_201_CREATED
)
def create_split_rule(
    payload: SplitRuleCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _validate_destination(db, user.id, payload.destination_type, payload.destination_id)
    rule = SplitRule(owner_id=user.id, **payload.model_dump())
    db.add(rule)
    db.commit()
    db.refresh(rule)
    return rule


@router.get("/split-rules", response_model=list[SplitRuleRead])
def list_split_rules(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    return list(
        db.scalars(
            select(SplitRule)
            .where(SplitRule.owner_id == user.id)
            .order_by(SplitRule.priority, SplitRule.created_at)
        )
    )


@router.patch("/split-rules/{rule_id}", response_model=SplitRuleRead)
def update_split_rule(
    rule_id: str,
    payload: SplitRuleUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rule = _get_owned(db, SplitRule, rule_id, user.id)
    updates = payload.model_dump(exclude_unset=True)
    kind = updates.get("kind", rule.kind)
    amount = updates.get("value", rule.value)
    if kind == "percentage" and amount > 10000:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Percentage must not exceed 10000 bps",
        )
    destination_type = updates.get("destination_type", rule.destination_type)
    destination_id = updates.get("destination_id", rule.destination_id)
    _validate_destination(db, user.id, destination_type, destination_id)
    for key, value in updates.items():
        setattr(rule, key, value)
    db.commit()
    db.refresh(rule)
    return rule


@router.delete("/split-rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_split_rule(
    rule_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    rule = _get_owned(db, SplitRule, rule_id, user.id)
    if db.scalar(select(SplitAllocation.id).where(SplitAllocation.rule_id == rule.id)):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Rule has history; deactivate it instead of deleting it",
        )
    db.delete(rule)
    db.commit()


def _validate_destination(
    db: Session, owner_id: str, destination_type: str, destination_id: str
) -> None:
    model = Wallet if destination_type == "wallet" else Beneficiary
    if not db.scalar(
        select(model.id).where(model.id == destination_id, model.owner_id == owner_id)
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Destination is not owned by this user",
        )
