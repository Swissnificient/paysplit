import hashlib
import hmac
import json
import sys
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select


def main() -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from app.config import settings
    from app.database import SessionLocal
    from app.main import app
    from app.models import SplitJob
    from app.workers.splits import process_split_job

    secret = settings.paystack_secret_key
    if not secret or not secret.startswith("sk_test_"):
        raise RuntimeError(
            "The local demo requires a Paystack test secret key (sk_test_...)"
        )

    demo_id = uuid4().hex
    email = f"demo-{demo_id}@example.com"
    password = f"Demo-{uuid4().hex}-Password"

    with TestClient(app) as client:
        registered = client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": password},
        )
        registered.raise_for_status()
        login = client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": password},
        )
        login.raise_for_status()
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        wallet = client.post(
            "/api/v1/wallets", headers=headers, json={"name": "Demo savings"}
        )
        wallet.raise_for_status()
        rule = client.post(
            "/api/v1/split-rules",
            headers=headers,
            json={
                "name": "Demo allocation",
                "kind": "fixed",
                "value": 1000,
                "destination_type": "wallet",
                "destination_id": wallet.json()["id"],
            },
        )
        rule.raise_for_status()

        event_body = json.dumps(
            {
                "event": "charge.success",
                "data": {
                    "reference": f"demo-{demo_id}",
                    "amount": 10000,
                    "currency": "NGN",
                    "status": "success",
                    "metadata": {"user_id": registered.json()["id"]},
                },
            },
            separators=(",", ":"),
        ).encode()
        signature = hmac.new(secret.encode(), event_body, hashlib.sha512).hexdigest()
        payin = client.post(
            "/api/v1/webhooks/paystack",
            content=event_body,
            headers={
                "content-type": "application/json",
                "x-paystack-signature": signature,
            },
        )
        payin.raise_for_status()

        with SessionLocal() as db:
            job_id = db.scalar(
                select(SplitJob.id).where(
                    SplitJob.payment_id == payin.json()["payment_id"]
                )
            )
        if job_id is None:
            raise RuntimeError("The successful pay-in did not enqueue a split job")
        process_split_job(job_id)

        wallet_result = client.get(
            f"/api/v1/wallets/{wallet.json()['id']}", headers=headers
        )
        wallet_result.raise_for_status()
        balance = wallet_result.json()["balance_kobo"]
        if balance != 1000:
            raise RuntimeError(
                f"Expected a 1000-kobo demo wallet balance, received {balance}"
            )

    print(
        "PaySplit local demo passed: signed pay-in, automatic split, "
        "ledger wallet credit."
    )


if __name__ == "__main__":
    main()
