import json

import httpx

from app.config import settings


class SmileIDUnavailable(Exception):
    def __init__(self, message: str, *, outcome_unknown: bool = False) -> None:
        super().__init__(message)
        self.outcome_unknown = outcome_unknown


class SmileIDClient:
    def __init__(self) -> None:
        required = {
            "SMILE_ID_PARTNER_ID": settings.smile_id_partner_id,
            "SMILE_ID_API_KEY": settings.smile_id_api_key,
            "SMILE_ID_CALLBACK_URL": settings.smile_id_callback_url,
            "SMILE_ID_PRIVACY_POLICY_URL": settings.smile_id_privacy_policy_url,
        }
        missing = [name for name, value in required.items() if not value]
        if missing:
            raise SmileIDUnavailable(
                "Smile ID configuration is incomplete: " + ", ".join(missing)
            )
        if (
            not settings.smile_id_partner_id.isdigit()
            or settings.smile_id_partner_id.startswith("0")
        ):
            raise SmileIDUnavailable(
                "SMILE_ID_PARTNER_ID must be numeric with no leading zeroes"
            )
        if not settings.smile_id_base_url.startswith("https://"):
            raise SmileIDUnavailable("SMILE_ID_BASE_URL must use HTTPS")
        if not settings.smile_id_callback_url.startswith("https://"):
            raise SmileIDUnavailable("SMILE_ID_CALLBACK_URL must use HTTPS")
        if not settings.smile_id_privacy_policy_url.startswith("https://"):
            raise SmileIDUnavailable("SMILE_ID_PRIVACY_POLICY_URL must use HTTPS")

        self.base_url = settings.smile_id_base_url.rstrip("/")
        self.partner_id = settings.smile_id_partner_id
        self.api_key = settings.smile_id_api_key

    async def submit_biometric_kyc(
        self,
        *,
        kyc_record_id: str,
        user_id: str,
        document_type: str,
        number: str,
        given_names: str,
        last_name: str,
        email: str,
        selfie_image: bytes,
        liveness_images: list[bytes],
        consent: dict,
    ) -> str:
        async with httpx.AsyncClient(timeout=30) as client:
            token = await self._get_token(client)
            id_type = "BVN" if document_type == "bvn" else "NIN_SLIP"
            data = {
                "consent": json.dumps(
                    {
                        **consent,
                        "notice_privacy_policy_url": (
                            settings.smile_id_privacy_policy_url
                        ),
                    }
                ),
                "country": "NG",
                "id_type": id_type,
                "id_number": number,
                "user_details": json.dumps(
                    {
                        "given_names": given_names,
                        "last_name": last_name,
                        "email": email,
                    }
                ),
                "user_id": user_id,
                "callback_url": settings.smile_id_callback_url,
                "partner_params": json.dumps({"paysplit_kyc_id": kyc_record_id}),
            }
            files = [
                ("selfie_image", ("selfie.jpg", selfie_image, "image/jpeg")),
                *[
                    (
                        "liveness_images",
                        (f"liveness-{index + 1}.jpg", image, "image/jpeg"),
                    )
                    for index, image in enumerate(liveness_images)
                ],
            ]
            try:
                response = await client.post(
                    f"{self.base_url}/v3/biometric_kyc",
                    headers={
                        "SmileID-Partner-ID": self.partner_id,
                        "SmileID-Token": token,
                        "Accept": "application/json",
                    },
                    data=data,
                    files=files,
                )
                response.raise_for_status()
                body = response.json()
            except httpx.HTTPStatusError as exc:
                raise SmileIDUnavailable(
                    f"Smile ID verification submission failed "
                    f"(HTTP {exc.response.status_code})",
                    outcome_unknown=exc.response.status_code >= 500,
                ) from exc
            except httpx.TimeoutException as exc:
                raise SmileIDUnavailable(
                    "Smile ID submission timed out; its outcome is unknown",
                    outcome_unknown=True,
                ) from exc
            except httpx.RequestError as exc:
                raise SmileIDUnavailable(
                    "Smile ID could not be reached; submission outcome is unknown",
                    outcome_unknown=True,
                ) from exc
            except ValueError as exc:
                raise SmileIDUnavailable(
                    "Smile ID returned an invalid submission response",
                    outcome_unknown=True,
                ) from exc

        job_id = body.get("job_id") if isinstance(body, dict) else None
        if response.status_code != 202 or not isinstance(job_id, str) or not job_id:
            raise SmileIDUnavailable(
                "Smile ID returned an invalid accepted response",
                outcome_unknown=True,
            )
        return job_id

    async def get_verification_status(self, job_id: str) -> dict:
        async with httpx.AsyncClient(timeout=20) as client:
            token = await self._get_token(client)
            try:
                response = await client.get(
                    f"{self.base_url}/v3/status/{job_id}",
                    headers={
                        "SmileID-Partner-ID": self.partner_id,
                        "SmileID-Token": token,
                        "Accept": "application/json",
                    },
                )
                response.raise_for_status()
                body = response.json()
            except httpx.HTTPStatusError as exc:
                raise SmileIDUnavailable(
                    f"Smile ID status check failed (HTTP {exc.response.status_code})"
                ) from exc
            except httpx.TimeoutException as exc:
                raise SmileIDUnavailable("Smile ID status check timed out") from exc
            except httpx.RequestError as exc:
                raise SmileIDUnavailable(
                    "Smile ID status service is unreachable"
                ) from exc
            except ValueError as exc:
                raise SmileIDUnavailable(
                    "Smile ID returned an invalid status response"
                ) from exc
        if not isinstance(body, dict):
            raise SmileIDUnavailable("Smile ID returned an invalid status response")
        return body

    async def _get_token(self, client: httpx.AsyncClient) -> str:
        try:
            response = await client.post(
                f"{self.base_url}/v3/token",
                headers={
                    "SmileID-Partner-ID": self.partner_id,
                    "SmileID-API-Key": self.api_key,
                    "Accept": "application/json",
                },
                files={"product": (None, "biometric_kyc")},
            )
            response.raise_for_status()
            body = response.json()
        except httpx.HTTPStatusError as exc:
            raise SmileIDUnavailable(
                f"Smile ID token request failed (HTTP {exc.response.status_code})"
            ) from exc
        except httpx.TimeoutException as exc:
            raise SmileIDUnavailable("Smile ID token request timed out") from exc
        except httpx.RequestError as exc:
            raise SmileIDUnavailable("Smile ID token service is unreachable") from exc
        except ValueError as exc:
            raise SmileIDUnavailable(
                "Smile ID returned an invalid token response"
            ) from exc

        token = body.get("token") if isinstance(body, dict) else None
        if not isinstance(token, str) or not token:
            raise SmileIDUnavailable("Smile ID token response did not contain a token")
        return token
