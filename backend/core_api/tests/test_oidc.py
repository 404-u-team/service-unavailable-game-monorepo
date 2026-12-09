import json
from datetime import UTC, datetime
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.requests import Request

from src.api.routers.auth import internal_return, oidc_callback
from src.config import OIDCProvider
from src.services import oidc
from src.services.auth import AuthError


class OidcTokenTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.issuer = "https://example.com"
        cls.metadata = {
            "issuer": cls.issuer,
            "authorization_endpoint": cls.issuer + "/authorize",
            "token_endpoint": cls.issuer + "/token",
            "jwks_uri": cls.issuer + "/jwks",
        }
        cls.provider = OIDCProvider(
            name="Test provider", issuer=cls.issuer, client_id="workbench", client_secret="test-secret"
        )
        cls.public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(cls.private_key.public_key()))
        cls.public["kid"] = "current"

    def authenticate(self, **overrides):
        issued = int(datetime.now(UTC).timestamp())
        payload = {
            "iss": self.issuer, "sub": "candidate", "aud": "workbench", "nonce": "initiator",
            "iat": issued, "exp": issued + 120, "email": "test@example.com", "email_verified": True,
        } | overrides
        encoded = jwt.encode(payload, self.private_key, algorithm="RS256", headers={"kid": "current"})
        with patch.object(oidc, "discovery", return_value=(self.provider, self.metadata)), patch.object(
            oidc, "json_request", side_effect=[{"id_token": encoded}, {"keys": [self.public]}]
        ):
            return oidc.exchange("example", "test-code", {"verifier": "verifier", "nonce": "initiator"})

    def test_identity_is_bound_to_authorization_request_and_client(self):
        self.assertEqual(self.authenticate()["sub"], "candidate")
        for changes in (
            {"nonce": "another request"},
            {"aud": "another client"},
            {"aud": ["workbench", "other"], "azp": "other"},
            {"iss": "https://another.example"},
            {"exp": 0},
        ):
            with self.subTest(changes=changes), self.assertRaises(AuthError):
                self.authenticate(**changes)


class OidcReturnTests(IsolatedAsyncioTestCase):
    async def test_email_confirmation_preserves_guest_save(self):
        save = uuid4()
        location = internal_return("", save)
        request = Request({"type": "http", "headers": []})
        service = AsyncMock()
        account = {"email_verified_at": None}
        with patch.object(oidc, "complete", return_value=("session", location, account)):
            response = await oidc_callback("example", request, service, state="test", code="test")
        self.assertEqual(response.headers["location"], f"/?view=account&save={save}")
        service.send_code.assert_awaited_once_with(account, "verify")
