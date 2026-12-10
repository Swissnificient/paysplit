import json

import httpx
import pytest

from app.config import settings
from app.integrations import smileid
from app.integrations.smileid import SmileIDClient


@pytest.mark.asyncio
async def test_smileid_submits_biometric_kyc_and_confirms_status(monkeypatch):
    seen = []
    monkeypatch.setattr(settings, "smile_id_partner_id", "123456")
    monkeypatch.setattr(settings, "smile_id_api_key", "test-api-key")
    monkeypatch.setattr(settings, "smile_id_base_url", "https://sandbox.example")
    monkeypatch.setattr(
        settings,
        "smile_id_callback_url",
        "https://api.example.test/api/v1/kyc/webhook",
    )
    monkeypatch.setattr(
        settings,
        "smile_id_privacy_policy_url",
        "https://example.test/privacy",
    )

    class ClientStub:
        def __init__(self, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def post(self, url, headers, **kwargs):
            seen.append((url, headers, kwargs))
            if url.endswith("/v3/token"):
                return httpx.Response(
                    200,
                    json={"token": "short-lived-token"},
                    request=httpx.Request("POST", url),
                )
            return httpx.Response(
                202,
                json={
                    "status": "accepted",
                    "job_id": "job_01m326p53pe1ztjdxh2d9jn9ck",
                    "user_id": "user-123",
                },
                request=httpx.Request("POST", url),
            )

        async def get(self, url, headers):
            seen.append((url, headers, {}))
            return httpx.Response(
                200,
                json={
                    "status": "clear",
                    "job_id": "job_01m326p53pe1ztjdxh2d9jn9ck",
                    "user_id": "user-123",
                },
                request=httpx.Request("GET", url),
            )

    monkeypatch.setattr(smileid.httpx, "AsyncClient", ClientStub)
    client = SmileIDClient()
    job_id = await client.submit_biometric_kyc(
        kyc_record_id="kyc-123",
        user_id="user-123",
        document_type="nin",
        number="12345678901",
        given_names="Amina Fatou",
        last_name="Clearwater",
        email="amina.clearwater@example.com",
        selfie_image=b"selfie",
        liveness_images=[b"frame"] * 6,
        consent={
            "granted": True,
            "granted_at": "2026-12-09T14:00:00Z",
            "notice_language": "EN",
        },
    )
    result = await client.get_verification_status(job_id)

    assert job_id == "job_01m326p53pe1ztjdxh2d9jn9ck"
    assert result["status"] == "clear"
    token_url, token_headers, token_kwargs = seen[0]
    assert token_url == "https://sandbox.example/v3/token"
    assert token_headers["SmileID-API-Key"] == "test-api-key"
    assert token_kwargs["files"] == {"product": (None, "biometric_kyc")}
    assert "data" not in token_kwargs

    submission_url, submission_headers, submission_kwargs = seen[1]
    assert submission_url == "https://sandbox.example/v3/biometric_kyc"
    assert submission_headers["SmileID-Token"] == "short-lived-token"
    data = submission_kwargs["data"]
    assert data["id_type"] == "NIN_SLIP"
    assert data["id_number"] == "12345678901"
    assert json.loads(data["consent"])["notice_privacy_policy_url"] == (
        "https://example.test/privacy"
    )
    assert json.loads(data["partner_params"]) == {"paysplit_kyc_id": "kyc-123"}
    files = submission_kwargs["files"]
    assert [name for name, _ in files].count("liveness_images") == 6
    assert [name for name, _ in files].count("selfie_image") == 1
    assert seen[2][0] == "https://sandbox.example/v3/token"
    assert seen[3][0].endswith(f"/v3/status/{job_id}")
