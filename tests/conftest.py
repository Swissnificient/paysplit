import os

os.environ["DATABASE_URL"] = "sqlite://"
os.environ["JWT_SECRET_KEY"] = "test-only-signing-key-with-at-least-32-characters"
os.environ["BENEFICIARY_ENCRYPTION_KEY"] = (
    "4LUaIftxc_J2fTgYmlCoCAHs0fAiMZisEy7K_pCjD8s="
)
os.environ["PAYSTACK_SECRET_KEY"] = "test-paystack-secret"
os.environ["SMILE_ID_PARTNER_ID"] = "123456"
os.environ["SMILE_ID_API_KEY"] = "test-smileid-secret"
os.environ["SMILE_ID_BASE_URL"] = "https://testapi.smileidentity.com"
os.environ["SMILE_ID_CALLBACK_URL"] = "https://api.example.test/api/v1/kyc/webhook"
os.environ["SMILE_ID_PRIVACY_POLICY_URL"] = "https://example.test/privacy"
os.environ["AUTO_CREATE_TABLES"] = "false"

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.main import app


@pytest.fixture
def client():
    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(
        bind=test_engine, autoflush=False, expire_on_commit=False
    )
    Base.metadata.create_all(bind=test_engine)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(bind=test_engine)
        test_engine.dispose()


def register(client: TestClient, email: str) -> tuple[str, str]:
    result = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "secure-test-password"},
    )
    assert result.status_code == 201
    user_id = result.json()["id"]
    token = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "secure-test-password"},
    ).json()["access_token"]
    return user_id, token
