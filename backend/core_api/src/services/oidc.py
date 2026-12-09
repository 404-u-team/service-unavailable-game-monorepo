import json
import secrets
from asyncio import to_thread
from base64 import b64encode, urlsafe_b64encode
from hashlib import sha256
from urllib.error import URLError
from urllib.parse import quote_plus, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import asyncpg
import jwt
from email_validator import EmailNotValidError, validate_email

from src.config import settings
from src.repositories.users import AccountAlreadyExists
from src.services.auth import AuthError, AuthService, recent, token_hash


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def provider_config(key: str):
    config = settings.oidc_providers.get(key)
    if config is None or config.issuer.scheme != "https":
        raise AuthError("This sign-in provider is unavailable.", 404)
    return config


def json_request(url: str, data: dict | None = None, *, authorization: str = "") -> dict:
    if urlsplit(url).scheme != "https":
        raise AuthError("This sign-in provider is unavailable.", 502)
    headers = {"Accept": "application/json"}
    if authorization:
        headers["Authorization"] = authorization
    request = Request(url, data=urlencode(data).encode() if data else None, headers=headers)
    try:
        with build_opener(NoRedirect()).open(request, timeout=8) as response:
            payload = response.read(1_048_577)
        if len(payload) > 1_048_576:
            raise ValueError("provider response exceeds limit")
        result = json.loads(payload)
        if not isinstance(result, dict):
            raise ValueError("invalid provider response")
        return result
    except (URLError, OSError, ValueError) as error:
        raise AuthError("This sign-in provider is unavailable.", 502) from error


def discovery(key: str):
    provider = provider_config(key)
    issuer = str(provider.issuer)
    # HttpUrl adds a slash to bare origins. Most issuer identifiers omit it.
    allowed = {issuer}
    if urlsplit(issuer).path == "/":
        allowed.add(issuer.rstrip("/"))
    metadata = json_request(issuer.rstrip("/") + "/.well-known/openid-configuration")
    if metadata.get("issuer") not in allowed or any(
        not isinstance(metadata.get(k), str) or urlsplit(metadata[k]).scheme != "https"
        for k in ("authorization_endpoint", "token_endpoint", "jwks_uri")
    ):
        raise AuthError("This sign-in provider is unavailable.", 502)
    return provider, metadata


def callback_uri(key: str) -> str:
    return f"{settings.public_origin.rstrip('/')}/api/auth/oidc/{key}/callback"


def exchange(key: str, code: str, pending):
    provider, metadata = discovery(key)
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": callback_uri(key),
        "code_verifier": pending["verifier"],
    }
    methods = metadata.get("token_endpoint_auth_methods_supported", ["client_secret_basic"])
    secret = provider.client_secret.get_secret_value()
    authorization = ""
    if "client_secret_basic" in methods:
        credentials = f"{quote_plus(provider.client_id)}:{quote_plus(secret)}".encode()
        authorization = "Basic " + b64encode(credentials).decode()
    elif "client_secret_post" in methods:
        form["client_id"] = provider.client_id
        form["client_secret"] = secret
    else:
        raise AuthError("This sign-in provider is unavailable.", 502)
    token = json_request(metadata["token_endpoint"], form, authorization=authorization).get("id_token")
    if not isinstance(token, str) or len(token) > 16_384:
        raise AuthError("The sign-in provider did not return a valid identity.", 401)
    try:
        header = jwt.get_unverified_header(token)
        kid = header.get("kid")
        if header.get("alg") != "RS256" or not kid:
            raise jwt.InvalidTokenError("unsupported token signature")
        keys = json_request(metadata["jwks_uri"]).get("keys", [])
        key_data = next(k for k in keys if k.get("kid") == kid and k.get("kty") == "RSA" and k.get("use", "sig") == "sig")
        claims = jwt.decode(
            token, jwt.PyJWK.from_dict(key_data, algorithm="RS256").key,
            algorithms=["RS256"], issuer=metadata["issuer"], audience=provider.client_id,
            options={"require": ["iss", "aud", "sub", "exp", "iat", "nonce"]},
        )
        if claims["nonce"] != pending["nonce"] or (
            isinstance(claims["aud"], list) and len(claims["aud"]) > 1
            and claims.get("azp") != provider.client_id
        ):
            raise jwt.InvalidTokenError("invalid token binding")
        if claims.get("azp", provider.client_id) != provider.client_id:
            raise jwt.InvalidTokenError("invalid authorized party")
        if not claims["sub"] or len(claims["sub"]) > 255:
            raise jwt.InvalidTokenError("invalid subject")
        return claims
    except (jwt.PyJWTError, StopIteration, TypeError, AttributeError) as error:
        raise AuthError("The sign-in provider did not return a valid identity.", 401) from error


async def start(service: AuthService, key: str, account, session: str | None, return_to: str, link: bool):
    if link and (not account or not recent(account) or not account["email_verified_at"]):
        raise AuthError("Sign in again before changing sign-in methods.", 403)
    provider, metadata = await to_thread(discovery, key)
    state, verifier, nonce = (secrets.token_urlsafe(32) for _ in range(3))
    await service.repository.put_oidc_request(
        token_hash(state), key, verifier, nonce, token_hash(session) if link else None,
        account["id"] if link else None, return_to,
    )
    challenge = urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("=")
    redirect = metadata["authorization_endpoint"] + ("&" if "?" in metadata["authorization_endpoint"] else "?")
    return state, redirect + urlencode({
        "client_id": provider.client_id, "redirect_uri": callback_uri(key), "response_type": "code",
        "scope": "openid email profile", "state": state, "nonce": nonce,
        "code_challenge": challenge, "code_challenge_method": "S256",
    })


async def complete(service: AuthService, key: str, state: str, code: str, binding: str, account, session: str | None):
    if not state or not code or not secrets.compare_digest(state, binding):
        raise AuthError("The sign-in request expired. Start again.", 400)
    pending = None
    if session and account:
        pending = await service.repository.take_oidc_request(token_hash(state), key, token_hash(session))
    if pending is None:
        pending = await service.repository.take_oidc_request(token_hash(state), key, None)
    if pending is None:
        raise AuthError("The sign-in request expired. Start again.", 400)
    claims = await to_thread(exchange, key, code, pending)
    issuer, subject = claims["iss"], claims["sub"]
    try:
        async with service.repository.transaction() as connection:
            user = await service.repository.identity_user(connection, issuer, subject)
            if pending["user_id"]:
                if not account or pending["user_id"] != account["id"] or not recent(account):
                    raise AuthError("Sign in again before changing sign-in methods.", 403)
                if user and user != account["id"]:
                    raise AuthError("This provider identity is already connected.", 409)
                if not user:
                    await service.repository.lock_account(connection, account["id"])
                    await service.repository.link(connection, account["id"], issuer, subject, key)
                return None, pending["return_to"], account
            if user is None:
                try:
                    email = validate_email(claims.get("email") or "", check_deliverability=False).normalized.lower()
                except EmailNotValidError as error:
                    raise AuthError("The provider did not return an email address.") from error
                verified = claims.get("email_verified") is True
                if not verified and not (settings.smtp_host and settings.smtp_from):
                    raise AuthError("Email delivery is unavailable.", 503)
                created = await service.repository.create(connection, f"player_{secrets.token_hex(6)}", email, None, verified)
                user = created["id"]
                await service.repository.link(connection, user, issuer, subject, key)
            fresh = await service.create_session(connection, user)
    except (AccountAlreadyExists, asyncpg.UniqueViolationError) as error:
        raise AuthError("Sign in to your account first, then connect this provider.", 409) from error
    return fresh, pending["return_to"], await service.repository.by_id(user)
