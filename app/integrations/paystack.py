import httpx

from app.config import settings


class PaystackError(Exception):
    def __init__(self, message: str, *, outcome_unknown: bool = False):
        super().__init__(message)
        self.outcome_unknown = outcome_unknown


class PaystackClient:
    def __init__(self) -> None:
        if not settings.paystack_secret_key:
            raise PaystackError("PAYSTACK_SECRET_KEY is not configured")
        self.base_url = settings.paystack_base_url.rstrip("/")
        self.headers = {
            "Authorization": f"Bearer {settings.paystack_secret_key}",
            "Content-Type": "application/json",
        }

    async def assign_dedicated_account(self, payload: dict) -> dict:
        return await self._request("POST", "/dedicated_account/assign", payload)

    async def create_transfer_recipient(
        self, *, name: str, account_number: str, bank_code: str
    ) -> dict:
        return await self._request(
            "POST",
            "/transferrecipient",
            {
                "type": "nuban",
                "name": name,
                "account_number": account_number,
                "bank_code": bank_code,
                "currency": "NGN",
            },
        )

    async def initiate_transfer(
        self, *, amount_kobo: int, recipient_code: str, reference: str
    ) -> dict:
        return await self._request(
            "POST",
            "/transfer",
            {
                "source": "balance",
                "amount": amount_kobo,
                "recipient": recipient_code,
                "reference": reference,
                "reason": "PaySplit automatic allocation",
            },
        )

    async def verify_transfer(self, reference: str) -> dict:
        return await self._request("GET", f"/transfer/verify/{reference}")

    async def refund_transaction(self, *, reference: str, amount_kobo: int) -> dict:
        return await self._request(
            "POST",
            "/refund",
            {
                "transaction": reference,
                "amount": amount_kobo,
                "merchant_note": "Unverified user's daily pay-in limit exceeded",
            },
        )

    async def finalize_transfer(self, transfer_code: str, otp: str) -> dict:
        return await self._request(
            "POST",
            "/transfer/finalize_transfer",
            {"transfer_code": transfer_code, "otp": otp},
        )

    async def _request(
        self, method: str, path: str, payload: dict | None = None
    ) -> dict:
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                if method == "POST":
                    response = await client.post(
                        f"{self.base_url}{path}",
                        headers=self.headers,
                        json=payload,
                    )
                else:
                    response = await client.get(
                        f"{self.base_url}{path}", headers=self.headers
                    )
        except httpx.TimeoutException as exc:
            raise PaystackError(
                "Paystack request timed out; outcome is unknown",
                outcome_unknown=True,
            ) from exc
        except httpx.RequestError as exc:
            raise PaystackError(
                "Paystack could not be reached; request outcome is unknown",
                outcome_unknown=True,
            ) from exc

        if response.status_code >= 500:
            raise PaystackError(
                f"Paystack returned HTTP {response.status_code}; outcome is unknown",
                outcome_unknown=True,
            )
        if response.status_code >= 400:
            raise PaystackError(
                f"Paystack rejected the request (HTTP {response.status_code})"
            )
        try:
            body = response.json()
        except ValueError as exc:
            raise PaystackError(
                "Paystack returned invalid JSON; request outcome is unknown",
                outcome_unknown=True,
            ) from exc
        if not isinstance(body, dict) or body.get("status") is not True:
            raise PaystackError("Paystack rejected the request")
        data = body.get("data")
        if not isinstance(data, dict):
            raise PaystackError(
                "Paystack returned an incomplete response; outcome is unknown",
                outcome_unknown=True,
            )
        return data
