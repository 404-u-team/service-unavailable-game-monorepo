import asyncio
import hashlib
import hmac
import secrets
import smtplib
import ssl
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from urllib.parse import urlencode
from uuid import UUID

import asyncpg
from pwdlib import PasswordHash

from src.api.schemas import ProviderView, UserResponse
from src.config import settings
from src.repositories.users import AccountAlreadyExists, UserRepository

SESSION_COOKIE = "su_account"
OIDC_COOKIE = "su_oidc"
PASSWORDS = PasswordHash.recommended()
DUMMY_HASH = PASSWORDS.hash(secrets.token_urlsafe())


class AuthError(ValueError):
    def __init__(self, detail: str, status: int = 400):
        super().__init__(detail)
        self.status = status


def token_hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def recent(account) -> bool:
    return datetime.now(UTC) - account["signed_in_at"] < timedelta(minutes=15)


def challenge_digest(user: UUID, purpose: str, value: str) -> str:
    key = hmac.digest(settings.jwt_secret.encode(), b"service-unavailable/auth/challenge/v1", "sha256")
    return hmac.digest(key, f"{user}:{purpose}:{value}".encode(), "sha256").hex()


def send_mail(address: str, subject: str, body: str) -> None:
    if not (settings.smtp_host and settings.smtp_from):
        raise AuthError("Email delivery is unavailable.", 503)
    message = EmailMessage()
    message["From"] = settings.smtp_from
    message["To"] = address
    message["Subject"] = subject
    message.set_content(body)
    try:
        if settings.smtp_ssl:
            connection = smtplib.SMTP_SSL(
                settings.smtp_host, settings.smtp_port, timeout=8, context=ssl.create_default_context()
            )
        else:
            connection = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=8)
        with connection as server:
            if settings.smtp_starttls and not settings.smtp_ssl:
                server.starttls(context=ssl.create_default_context())
            if settings.smtp_username:
                server.login(settings.smtp_username, settings.smtp_password.get_secret_value())
            server.send_message(message)
    except (OSError, smtplib.SMTPException) as error:
        raise AuthError("Email delivery is unavailable.", 503) from error


class AuthService:
    def __init__(self, repository: UserRepository):
        self.repository = repository

    async def session(self, token: str | None):
        return await self.repository.session(token_hash(token)) if token and len(token) <= 128 else None

    async def profile(self, account) -> UserResponse:
        identities = await self.repository.identities(account["id"])
        return UserResponse(
            id=account["id"],
            username=account["login"],
            email=account["email"],
            email_verified=account["email_verified_at"] is not None,
            password_enabled=account["password_hash"] is not None,
            providers=[
                ProviderView(key=row["provider"], name=settings.oidc_providers[row["provider"]].name)
                for row in identities if row["provider"] in settings.oidc_providers
            ],
        )

    async def create_session(self, connection, user: UUID) -> str:
        token = secrets.token_urlsafe(32)
        await self.repository.put_session(connection, token_hash(token), user, settings.refresh_token_expire_days)
        return token

    async def register(self, username: str, email: str, password: str):
        if not (settings.smtp_host and settings.smtp_from):
            raise AuthError("Email delivery is unavailable.", 503)
        digest = await asyncio.to_thread(PASSWORDS.hash, password)
        try:
            async with self.repository.transaction() as connection:
                account = await self.repository.create(connection, username.lower(), email.lower(), digest)
                token = await self.create_session(connection, account["id"])
        except (AccountAlreadyExists, asyncpg.UniqueViolationError) as error:
            raise AuthError("That email or username is already registered.", 409) from error
        return account, token

    async def login(self, email: str, password: str):
        account = await self.repository.by_email(email)
        digest = account["password_hash"] if account else None
        if not await asyncio.to_thread(PASSWORDS.verify, password, digest or DUMMY_HASH) or not digest:
            raise AuthError("Incorrect email or password.", 401)
        async with self.repository.transaction() as connection:
            current = await self.repository.lock_account(connection, account["id"])
            if not current or current["password_hash"] != digest:
                raise AuthError("Incorrect email or password.", 401)
            return current, await self.create_session(connection, account["id"])

    async def send_code(self, account, purpose: str) -> None:
        value = f"{secrets.randbelow(1_000_000):06}" if purpose == "verify" else secrets.token_hex(32)
        if not await self.repository.issue_challenge(
            account["id"], purpose, challenge_digest(account["id"], purpose, value),
            10 if purpose == "verify" else 30,
        ):
            if purpose == "verify":
                raise AuthError("Wait a minute before requesting another code.", 429)
            return
        if purpose == "verify":
            subject = "Service Unavailable — email confirmation"
            body = f"Your confirmation code is {value}. It expires in 10 minutes."
        else:
            subject = "Service Unavailable — password reset"
            query = urlencode({"reset": value, "email": account["email"]})
            body = f"Reset your password: {settings.public_origin.rstrip('/')}/?view=account#{query}"
        await asyncio.to_thread(send_mail, account["email"], subject, body)

    async def confirm(self, account, purpose: str, value: str, password: str | None = None):
        digest = challenge_digest(account["id"], purpose, value)
        replacement = await asyncio.to_thread(PASSWORDS.hash, password) if password is not None else None
        async with self.repository.transaction() as connection:
            await self.repository.lock_account(connection, account["id"])
            challenge = await self.repository.challenge(connection, account["id"], purpose)
            matched = bool(challenge and hmac.compare_digest(challenge["digest"], digest))
            if challenge:
                await self.repository.consume_challenge(connection, account["id"], purpose, matched)
            if matched and replacement is not None:
                await self.repository.change_password(connection, account["id"], replacement)
            elif matched:
                await self.repository.verify(connection, account["id"])
        if not matched:
            raise AuthError("The code is incorrect or expired.")
        return await self.repository.by_id(account["id"])

    async def set_password(self, account, password: str, current_password: str | None):
        if not recent(account) or not account["email_verified_at"]:
            raise AuthError("Sign in again before changing sign-in methods.", 403)
        existing = account["password_hash"]
        if existing and not await asyncio.to_thread(PASSWORDS.verify, current_password or "", existing):
            raise AuthError("Incorrect email or password.", 401)
        digest = await asyncio.to_thread(PASSWORDS.hash, password)
        async with self.repository.transaction() as connection:
            current = await self.repository.lock_account(connection, account["id"])
            if current["password_hash"] != existing:
                raise AuthError("Sign in again before changing sign-in methods.", 403)
            await self.repository.change_password(connection, account["id"], digest)
            return await self.create_session(connection, account["id"])
