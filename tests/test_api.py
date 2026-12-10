import base64
import hashlib
import hmac
import json
import os
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

from conftest import register


def kyc_request_payload(document_type="bvn"):
    image = base64.b64encode(b"\xff\xd8test-image\xff\xd9").decode()
    image_url = f"data:image/jpeg;base64,{image}"
    return {
        "document_type": document_type,
        "number": "12345678901",
        "given_names": "Amina Fatou",
        "last_name": "Clearwater",
        "selfie_image": image_url,
        "liveness_images": [image_url] * 6,
        "consent": {
            "granted": True,
            "granted_at": datetime.now(timezone.utc).isoformat(),
            "notice_language": "EN",
        },
    }


def install_smileid_stub(monkeypatch, owner_id, provider_status="clear"):
    import app.modules.kyc.routes as kyc_routes

    class SmileIDStub:
        async def submit_biometric_kyc(self, **kwargs):
            assert kwargs["user_id"] == owner_id
            assert len(kwargs["liveness_images"]) == 6
            return f"job_{owner_id.replace('-', '')[:26]}"

        async def get_verification_status(self, job_id):
            return {
                "job_id": job_id,
                "user_id": owner_id,
                "status": provider_status,
                "reason": "spoof_detected" if provider_status == "block" else None,
            }

    monkeypatch.setattr(kyc_routes, "SmileIDClient", SmileIDStub)


def send_smileid_webhook(client, job_id):
    from app.config import settings

    timestamp = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    signed_value = f"{timestamp}{settings.smile_id_partner_id}sid_request"
    signature = base64.b64encode(
        hmac.new(
            settings.smile_id_api_key.encode(),
            signed_value.encode(),
            hashlib.sha256,
        ).digest()
    ).decode()
    return client.post(
        "/api/v1/kyc/webhook",
        json={"status": "block"},
        headers={
            "Response-Signature": signature,
            "Response-Timestamp": timestamp,
            "smileid-job-id": job_id,
        },
    )


def create_payin(client, user_id, reference, amount):
    body = json.dumps(
        {
            "event": "charge.success",
            "data": {
                "reference": reference,
                "amount": amount,
                "currency": "NGN",
                "status": "success",
                "metadata": {"user_id": user_id},
            },
        },
        separators=(",", ":"),
    ).encode()
    signature = hmac.new(
        os.environ["PAYSTACK_SECRET_KEY"].encode(), body, hashlib.sha512
    ).hexdigest()
    response = client.post(
        "/api/v1/webhooks/paystack",
        content=body,
        headers={"content-type": "application/json", "x-paystack-signature": signature},
    )
    return response, body, signature


def test_authentication_and_owner_scoped_beneficiaries(client):
    _, first_token = register(client, "first@example.com")
    _, second_token = register(client, "second@example.com")
    first_headers = {"Authorization": f"Bearer {first_token}"}
    second_headers = {"Authorization": f"Bearer {second_token}"}

    created = client.post(
        "/api/v1/beneficiaries",
        headers=first_headers,
        json={
            "name": "Test recipient",
            "bank_code": "058",
            "account_number": "0123456789",
        },
    )
    assert created.status_code == 201
    beneficiary = created.json()
    assert beneficiary["account_number_masked"] == "******6789"
    assert "0123456789" not in created.text
    assert (
        client.get(
            f"/api/v1/beneficiaries/{beneficiary['id']}", headers=second_headers
        ).status_code
        == 404
    )
    updated = client.patch(
        f"/api/v1/beneficiaries/{beneficiary['id']}",
        headers=first_headers,
        json={"name": "Updated recipient"},
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "Updated recipient"
    assert updated.json()["account_number_masked"] == "******6789"


def test_logout_and_password_reset_revoke_sessions_and_hide_account_existence(
    client, monkeypatch
):
    import app.modules.auth.routes as auth_routes

    email = "recovery@example.com"
    _, first_token = register(client, email)
    first_headers = {"Authorization": f"Bearer {first_token}"}
    assert client.post("/api/v1/auth/logout", headers=first_headers).status_code == 200
    assert client.get("/api/v1/auth/me", headers=first_headers).status_code == 401

    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "secure-test-password"},
    )
    active_token = login.json()["access_token"]
    active_headers = {"Authorization": f"Bearer {active_token}"}

    captured = {}

    def capture_encrypted_body(body):
        captured["body"] = body
        return "encrypted-reset-message"

    monkeypatch.setattr(auth_routes, "encrypt_secret", capture_encrypted_body)
    existing = client.post("/api/v1/auth/password-reset/request", json={"email": email})
    unknown = client.post(
        "/api/v1/auth/password-reset/request",
        json={"email": "not-registered@example.com"},
    )
    assert existing.status_code == unknown.status_code == 200
    assert existing.json() == unknown.json()

    reset_link = captured["body"].strip().splitlines()[-1]
    reset_token = parse_qs(urlparse(reset_link).query)["token"][0]
    reset = client.post(
        "/api/v1/auth/password-reset/confirm",
        json={
            "token": reset_token,
            "new_password": "new-secure-test-password",
        },
    )
    assert reset.status_code == 200
    assert client.get("/api/v1/auth/me", headers=active_headers).status_code == 401
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": "secure-test-password"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v1/auth/password-reset/confirm",
            json={
                "token": reset_token,
                "new_password": "another-secure-test-password",
            },
        ).status_code
        == 400
    )


def test_paystack_webhook_is_signed_and_deduplicated(client):
    user_id, _ = register(client, "payin@example.com")
    first, body, signature = create_payin(client, user_id, "payin-ref-001", 125000)
    second = client.post(
        "/api/v1/webhooks/paystack",
        content=body,
        headers={"content-type": "application/json", "x-paystack-signature": signature},
    )
    assert first.status_code == 200
    assert second.json()["duplicate"] is True
    invalid_signature = client.post(
        "/api/v1/webhooks/paystack",
        content=body,
        headers={"content-type": "application/json", "x-paystack-signature": "invalid"},
    )
    assert invalid_signature.status_code == 401


def test_unverified_daily_payin_limit_queues_full_refund(client):
    user_id, token = register(client, "daily-limit@example.com")
    headers = {"Authorization": f"Bearer {token}"}

    accepted, _, _ = create_payin(client, user_id, "limit-pay-in-001", 60_000_000)
    over_limit, _, _ = create_payin(client, user_id, "limit-pay-in-002", 1)

    assert accepted.status_code == 200
    assert accepted.json()["refund_queued"] is False
    assert over_limit.status_code == 200
    assert over_limit.json()["refund_queued"] is True
    payments = {
        payment["provider_reference"]: payment
        for payment in client.get("/api/v1/payments", headers=headers).json()
    }
    assert payments["limit-pay-in-001"]["status"] == "success"
    assert payments["limit-pay-in-002"]["status"] == "refund_pending"

    duplicate, _, _ = create_payin(client, user_id, "limit-pay-in-002", 1)
    assert duplicate.json()["duplicate"] is True

    refund_event = json.dumps(
        {
            "event": "refund.processed",
            "data": {
                "id": 789,
                "amount": 1,
                "transaction": {"reference": "limit-pay-in-002"},
            },
        },
        separators=(",", ":"),
    ).encode()
    signature = hmac.new(
        os.environ["PAYSTACK_SECRET_KEY"].encode(), refund_event, hashlib.sha512
    ).hexdigest()
    response = client.post(
        "/api/v1/webhooks/paystack",
        content=refund_event,
        headers={
            "content-type": "application/json",
            "x-paystack-signature": signature,
        },
    )
    assert response.status_code == 200
    payments = {
        payment["provider_reference"]: payment
        for payment in client.get("/api/v1/payments", headers=headers).json()
    }
    assert payments["limit-pay-in-002"]["status"] == "refunded"

    after_refund, _, _ = create_payin(client, user_id, "limit-pay-in-003", 1)
    assert after_refund.json()["refund_queued"] is True


def test_verified_user_is_exempt_from_daily_payin_limit(client, monkeypatch):
    user_id, token = register(client, "verified-limit@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    install_smileid_stub(monkeypatch, user_id)
    submitted = client.post(
        "/api/v1/kyc/submit",
        headers=headers,
        json=kyc_request_payload(),
    )
    assert submitted.status_code == 202
    assert (
        send_smileid_webhook(client, submitted.json()["verification_id"]).status_code
        == 200
    )

    first, _, _ = create_payin(client, user_id, "verified-limit-001", 60_000_000)
    second, _, _ = create_payin(client, user_id, "verified-limit-002", 1)

    assert first.json()["refund_queued"] is False
    assert second.json()["refund_queued"] is False
    payments = {
        payment["provider_reference"]: payment
        for payment in client.get("/api/v1/payments", headers=headers).json()
    }
    assert payments["verified-limit-001"]["status"] == "success"
    assert payments["verified-limit-002"]["status"] == "success"


def test_unknown_dedicated_account_customer_is_not_mapped_by_metadata(client):
    user_id, _ = register(client, "unknown-customer@example.com")
    event = {
        "event": "charge.success",
        "data": {
            "reference": "unmapped-dva-payin",
            "amount": 9900,
            "currency": "NGN",
            "status": "success",
            "customer": {"customer_code": "CUS_not_registered"},
            "metadata": {"user_id": user_id},
        },
    }
    body = json.dumps(event, separators=(",", ":")).encode()
    signature = hmac.new(
        os.environ["PAYSTACK_SECRET_KEY"].encode(), body, hashlib.sha512
    ).hexdigest()

    response = client.post(
        "/api/v1/webhooks/paystack",
        content=body,
        headers={"content-type": "application/json", "x-paystack-signature": signature},
    )
    assert response.status_code == 422


def test_beneficiary_split_queues_transfer_and_callbacks_settle_once(
    client, monkeypatch
):
    user_id, token = register(client, "transfer@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    install_smileid_stub(monkeypatch, user_id)
    submitted = client.post(
        "/api/v1/kyc/submit",
        headers=headers,
        json=kyc_request_payload(),
    )
    assert submitted.status_code == 202
    assert submitted.json()["status"] == "pending"
    assert (
        send_smileid_webhook(client, submitted.json()["verification_id"]).status_code
        == 200
    )
    assert (
        client.get("/api/v1/kyc/status", headers=headers).json()["status"] == "verified"
    )

    beneficiary = client.post(
        "/api/v1/beneficiaries",
        headers=headers,
        json={
            "name": "Test recipient",
            "bank_code": "058",
            "account_number": "0123456789",
        },
    ).json()
    rule = client.post(
        "/api/v1/split-rules",
        headers=headers,
        json={
            "name": "Monthly transfer",
            "kind": "fixed",
            "value": 500,
            "destination_type": "beneficiary",
            "destination_id": beneficiary["id"],
        },
    )
    assert rule.status_code == 201
    payment_response, _, _ = create_payin(client, user_id, "transfer-payin-001", 1000)
    split = client.post(
        "/api/v1/splits/execute",
        headers={**headers, "Idempotency-Key": "transfer-split-001"},
        json={"payment_id": payment_response.json()["payment_id"]},
    )
    assert split.status_code == 201

    queued = client.get("/api/v1/transfers", headers=headers)
    assert queued.status_code == 200
    assert len(queued.json()) == 1
    transfer = queued.json()[0]
    assert transfer["status"] == "queued"
    assert transfer["amount_kobo"] == 500

    def send_transfer_event(event_name):
        body = json.dumps(
            {
                "event": event_name,
                "data": {
                    "reference": transfer["provider_reference"],
                    "transfer_code": "TRF_test_001",
                },
            },
            separators=(",", ":"),
        ).encode()
        signature = hmac.new(
            os.environ["PAYSTACK_SECRET_KEY"].encode(), body, hashlib.sha512
        ).hexdigest()
        return client.post(
            "/api/v1/webhooks/paystack",
            content=body,
            headers={
                "content-type": "application/json",
                "x-paystack-signature": signature,
            },
        )

    assert send_transfer_event("transfer.success").status_code == 200
    assert send_transfer_event("transfer.success").status_code == 200
    settled = client.get(f"/api/v1/transfers/{transfer['id']}", headers=headers)
    assert settled.json()["status"] == "success"
    assert send_transfer_event("transfer.reversed").status_code == 200
    assert send_transfer_event("transfer.reversed").status_code == 200
    reversed_transfer = client.get(
        f"/api/v1/transfers/{transfer['id']}", headers=headers
    )
    assert reversed_transfer.json()["status"] == "reversed"


def test_collection_account_is_provisioned_once_and_maps_payins(client, monkeypatch):
    import app.modules.payments.routes as payment_routes

    _, token = register(client, "collection@example.com")
    headers = {"Authorization": f"Bearer {token}"}

    class PaystackStub:
        calls = 0

        async def assign_dedicated_account(self, payload):
            self.calls += 1
            assert payload == {
                "email": "collection@example.com",
                "first_name": "Test",
                "last_name": "Person",
                "phone": "+2348012345678",
                "preferred_bank": "titan-paystack",
                "country": "NG",
            }
            return {
                "id": 12345,
                "account_name": "Test Person",
                "account_number": "0123456789",
                "currency": "NGN",
                "bank": {"name": "Test Bank"},
                "customer": {"customer_code": "CUS_test_001"},
            }

    provider = PaystackStub()
    monkeypatch.setattr(payment_routes, "PaystackClient", lambda: provider)
    request_data = {
        "first_name": "Test",
        "last_name": "Person",
        "phone": "+2348012345678",
    }

    created = client.post(
        "/api/v1/collection-accounts", headers=headers, json=request_data
    )
    existing = client.post(
        "/api/v1/collection-accounts", headers=headers, json=request_data
    )
    assert created.status_code == 201
    assert created.json()["account_number"] == "0123456789"
    assert existing.status_code == 200
    assert existing.json()["id"] == created.json()["id"]
    assert provider.calls == 1

    event = {
        "event": "charge.success",
        "data": {
            "reference": "dva-payin-001",
            "amount": 9900,
            "currency": "NGN",
            "status": "success",
            "customer": {"customer_code": "CUS_test_001"},
        },
    }
    body = json.dumps(event, separators=(",", ":")).encode()
    signature = hmac.new(
        os.environ["PAYSTACK_SECRET_KEY"].encode(), body, hashlib.sha512
    ).hexdigest()
    payin = client.post(
        "/api/v1/webhooks/paystack",
        content=body,
        headers={"content-type": "application/json", "x-paystack-signature": signature},
    )
    assert payin.status_code == 200
    payments = client.get("/api/v1/payments", headers=headers)
    assert payments.status_code == 200
    assert payments.json()[0]["provider_reference"] == "dva-payin-001"


def test_unknown_collection_account_outcome_cannot_be_retried(client, monkeypatch):
    import app.modules.payments.routes as payment_routes
    from app.integrations.paystack import PaystackError

    _, token = register(client, "collection-unknown@example.com")
    headers = {"Authorization": f"Bearer {token}"}

    class PaystackStub:
        calls = 0

        async def assign_dedicated_account(self, payload):
            self.calls += 1
            raise PaystackError(
                "Paystack request timed out; provisioning outcome is unknown",
                outcome_unknown=True,
            )

    provider = PaystackStub()
    monkeypatch.setattr(payment_routes, "PaystackClient", lambda: provider)
    request_data = {
        "first_name": "Unknown",
        "last_name": "Outcome",
        "phone": "+2348012345678",
    }

    failed = client.post(
        "/api/v1/collection-accounts", headers=headers, json=request_data
    )
    retry = client.post(
        "/api/v1/collection-accounts", headers=headers, json=request_data
    )
    assert failed.status_code == 502
    assert "outcome is unknown" in failed.json()["detail"]
    assert client.get("/api/v1/collection-accounts", headers=headers).status_code == 409
    assert retry.status_code == 409
    assert provider.calls == 1


def test_split_requires_successful_payin_and_preserves_idempotency(client):
    user_id, token = register(client, "split@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    wallet = client.post(
        "/api/v1/wallets", headers=headers, json={"name": "Savings"}
    ).json()
    rule1 = client.post(
        "/api/v1/split-rules",
        headers=headers,
        json={
            "name": "Savings fixed",
            "kind": "fixed",
            "value": 500,
            "destination_type": "wallet",
            "destination_id": wallet["id"],
        },
    )
    rule2 = client.post(
        "/api/v1/split-rules",
        headers=headers,
        json={
            "name": "Savings percentage",
            "kind": "percentage",
            "value": 1000,
            "destination_type": "wallet",
            "destination_id": wallet["id"],
        },
    )
    assert rule1.status_code == rule2.status_code == 201

    response, _, _ = create_payin(client, user_id, "split-payin-1", 10001)
    payment_id = response.json()["payment_id"]

    execute_headers = {**headers, "Idempotency-Key": "split-request-001"}
    request_data = {"payment_id": payment_id}
    first = client.post(
        "/api/v1/splits/execute", headers=execute_headers, json=request_data
    )
    replay = client.post(
        "/api/v1/splits/execute", headers=execute_headers, json=request_data
    )
    assert first.status_code == 201
    assert first.json()["allocated_kobo"] == 1500
    assert replay.json()["id"] == first.json()["id"]
    assert (
        client.get("/api/v1/payments", headers=headers).json()[0]["remaining_kobo"]
        == 8501
    )
    assert (
        client.get(f"/api/v1/wallets/{wallet['id']}", headers=headers).json()[
            "balance_kobo"
        ]
        == 1500
    )


def test_payment_receipt_and_statement_are_owner_scoped(client):
    user_id, token = register(client, "receipt-owner@example.com")
    _, other_token = register(client, "receipt-other@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    wallet = client.post(
        "/api/v1/wallets", headers=headers, json={"name": "Receipt savings"}
    ).json()
    rule = client.post(
        "/api/v1/split-rules",
        headers=headers,
        json={
            "name": "Receipt allocation",
            "kind": "fixed",
            "value": 500,
            "destination_type": "wallet",
            "destination_id": wallet["id"],
        },
    )
    assert rule.status_code == 201
    payment_response, _, _ = create_payin(client, user_id, "receipt-payin-001", 10000)
    payment_id = payment_response.json()["payment_id"]
    split = client.post(
        "/api/v1/splits/execute",
        headers={**headers, "Idempotency-Key": "receipt-split-001"},
        json={"payment_id": payment_id},
    )
    assert split.status_code == 201

    receipt = client.get(f"/api/v1/payments/{payment_id}/receipt", headers=headers)
    assert receipt.status_code == 200
    assert receipt.json()["provider_reference"] == "receipt-payin-001"
    assert receipt.json()["allocations"] == [
        {
            "destination_type": "wallet",
            "destination_id": wallet["id"],
            "destination_name": "Receipt savings",
            "amount_kobo": 500,
            "status": "credited",
        }
    ]
    assert (
        client.get(
            f"/api/v1/payments/{payment_id}/receipt",
            headers={"Authorization": f"Bearer {other_token}"},
        ).status_code
        == 404
    )

    statement = client.get("/api/v1/statements", headers=headers)
    assert statement.status_code == 200
    assert {item["kind"] for item in statement.json()} == {
        "payin",
        "wallet_credit",
    }
    assert all(item["related_payment_id"] == payment_id for item in statement.json())


def test_unverified_user_cannot_create_beneficiary_allocation(client):
    user_id, token = register(client, "unverified@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    beneficiary = client.post(
        "/api/v1/beneficiaries",
        headers=headers,
        json={"name": "Recipient", "bank_code": "058", "account_number": "0123456789"},
    ).json()
    rule = client.post(
        "/api/v1/split-rules",
        headers=headers,
        json={
            "name": "Transfer",
            "kind": "fixed",
            "value": 500,
            "destination_type": "beneficiary",
            "destination_id": beneficiary["id"],
        },
    )
    assert rule.status_code == 201
    payment_response, _, _ = create_payin(client, user_id, "kyc-gated-payin", 10000)
    assert (
        client.post(
            "/api/v1/splits/execute",
            headers={**headers, "Idempotency-Key": "kyc-gated-split"},
            json={"payment_id": payment_response.json()["payment_id"]},
        ).status_code
        == 403
    )


def test_kyc_waits_for_verified_smileid_status_before_unlocking(client, monkeypatch):
    user_id, token = register(client, "kyc@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    install_smileid_stub(monkeypatch, user_id)
    response = client.post(
        "/api/v1/kyc/submit",
        headers=headers,
        json=kyc_request_payload(),
    )
    assert response.status_code == 202
    assert response.json()["status"] == "pending"
    assert (
        client.get("/api/v1/kyc/status", headers=headers).json()["status"] == "pending"
    )

    callback = send_smileid_webhook(client, response.json()["verification_id"])
    assert callback.status_code == 200
    assert callback.json()["status"] == "verified"
    assert (
        client.get("/api/v1/kyc/status", headers=headers).json()["status"] == "verified"
    )


def test_kyc_provider_access_denial_is_actionable_without_echoing_secrets(
    client, monkeypatch
):
    import app.modules.kyc.routes as kyc_routes
    from app.integrations.smileid import SmileIDUnavailable

    _, token = register(client, "kyc-denied@example.com")

    class DeniedSmileID:
        async def submit_biometric_kyc(self, **kwargs):
            raise SmileIDUnavailable(
                "Smile ID verification submission failed (HTTP 403)"
            )

    monkeypatch.setattr(kyc_routes, "SmileIDClient", DeniedSmileID)
    response = client.post(
        "/api/v1/kyc/submit",
        headers={"Authorization": f"Bearer {token}"},
        json=kyc_request_payload(document_type="nin"),
    )
    assert response.status_code == 502
    assert response.json()["detail"].startswith(
        "Smile ID verification submission failed (HTTP 403)"
    )
    assert "API key value" not in response.text
