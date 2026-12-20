from secrets import token_urlsafe

from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from pydantic import SecretStr

TEST_ADMIN = {"username": "operator", "password": token_urlsafe(24)}
TEST_HASH = SecretStr(PasswordHasher().hash(TEST_ADMIN["password"]))


def sign_in(client: TestClient) -> None:
    client.base_url = "https://testserver"
    client.headers["Origin"] = "https://testserver"
    result = client.post("/api/v1/auth/login", json=TEST_ADMIN)
    assert result.status_code == 200, result.text
