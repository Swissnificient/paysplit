import httpx
import pytest

from app.integrations import paystack
from app.integrations.paystack import PaystackClient, PaystackError


@pytest.mark.asyncio
async def test_paystack_client_assigns_account_with_server_credentials(monkeypatch):
    seen = {}

    class ClientStub:
        def __init__(self, timeout):
            assert timeout == 20

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def post(self, url, headers, json):
            seen.update(url=url, headers=headers, payload=json)
            return httpx.Response(
                200,
                json={
                    "status": True,
                    "data": {"account_number": "0123456789"},
                },
            )

    monkeypatch.setattr(paystack.httpx, "AsyncClient", ClientStub)
    result = await PaystackClient().assign_dedicated_account(
        {"email": "user@example.com"}
    )

    assert result == {"account_number": "0123456789"}
    assert seen["url"] == "https://api.paystack.co/dedicated_account/assign"
    assert seen["headers"]["Authorization"] == "Bearer test-paystack-secret"
    assert seen["payload"] == {"email": "user@example.com"}


@pytest.mark.asyncio
async def test_paystack_timeout_is_reported_as_unknown_outcome(monkeypatch):
    class TimeoutClient:
        def __init__(self, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def post(self, url, headers, json):
            raise httpx.TimeoutException("provider timeout")

    monkeypatch.setattr(paystack.httpx, "AsyncClient", TimeoutClient)

    with pytest.raises(PaystackError, match="outcome is unknown") as error:
        await PaystackClient().assign_dedicated_account({"email": "user@example.com"})

    assert error.value.outcome_unknown is True


@pytest.mark.asyncio
async def test_paystack_refund_uses_provider_reference_and_full_amount(monkeypatch):
    seen = {}

    class ClientStub:
        def __init__(self, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def post(self, url, headers, json):
            seen.update(url=url, payload=json)
            return httpx.Response(
                200,
                json={"status": True, "data": {"id": 123, "status": "pending"}},
            )

    monkeypatch.setattr(paystack.httpx, "AsyncClient", ClientStub)
    result = await PaystackClient().refund_transaction(
        reference="payin-ref-123", amount_kobo=5000
    )

    assert result == {"id": 123, "status": "pending"}
    assert seen == {
        "url": "https://api.paystack.co/refund",
        "payload": {
            "transaction": "payin-ref-123",
            "amount": 5000,
            "merchant_note": "Unverified user's daily pay-in limit exceeded",
        },
    }


@pytest.mark.asyncio
async def test_paystack_transfer_methods_use_idempotent_reference(monkeypatch):
    seen = []

    class ClientStub:
        def __init__(self, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def post(self, url, headers, json):
            seen.append((url, json))
            if url.endswith("/transferrecipient"):
                return httpx.Response(
                    201, json={"status": True, "data": {"recipient_code": "RCP_1"}}
                )
            return httpx.Response(
                200,
                json={
                    "status": True,
                    "data": {
                        "status": "pending",
                        "transfer_code": "TRF_1",
                    },
                },
            )

        async def get(self, url, headers):
            seen.append((url, None))
            return httpx.Response(
                200,
                json={
                    "status": True,
                    "data": {"reference": "paysplit_123", "status": "success"},
                },
            )

    monkeypatch.setattr(paystack.httpx, "AsyncClient", ClientStub)
    client = PaystackClient()
    recipient = await client.create_transfer_recipient(
        name="Recipient",
        account_number="0123456789",
        bank_code="058",
    )
    initiated = await client.initiate_transfer(
        amount_kobo=500,
        recipient_code=recipient["recipient_code"],
        reference="paysplit_123",
    )
    verified = await client.verify_transfer("paysplit_123")

    assert initiated["status"] == "pending"
    assert verified["status"] == "success"
    assert seen == [
        (
            "https://api.paystack.co/transferrecipient",
            {
                "type": "nuban",
                "name": "Recipient",
                "account_number": "0123456789",
                "bank_code": "058",
                "currency": "NGN",
            },
        ),
        (
            "https://api.paystack.co/transfer",
            {
                "source": "balance",
                "amount": 500,
                "recipient": "RCP_1",
                "reference": "paysplit_123",
                "reason": "PaySplit automatic allocation",
            },
        ),
        ("https://api.paystack.co/transfer/verify/paysplit_123", None),
    ]


@pytest.mark.asyncio
async def test_paystack_finalizes_transfer_with_otp(monkeypatch):
    seen = {}

    class ClientStub:
        def __init__(self, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def post(self, url, headers, json):
            seen.update(url=url, payload=json)
            return httpx.Response(
                200,
                json={"status": True, "data": {"status": "pending"}},
            )

    monkeypatch.setattr(paystack.httpx, "AsyncClient", ClientStub)
    result = await PaystackClient().finalize_transfer("TRF_1", "123456")

    assert result == {"status": "pending"}
    assert seen == {
        "url": "https://api.paystack.co/transfer/finalize_transfer",
        "payload": {"transfer_code": "TRF_1", "otp": "123456"},
    }
