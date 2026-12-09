from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

import asyncpg


class AccountAlreadyExists(ValueError):
    pass


class UserRepository:
    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[asyncpg.Connection]:
        async with self.pool.acquire() as connection, connection.transaction():
            yield connection

    async def by_email(self, email: str):
        return await self.pool.fetchrow(
            """
            SELECT * FROM (
                SELECT users.*, count(*) OVER () AS matches FROM users WHERE lower(email)=lower($1)
            ) candidates WHERE matches=1 OR email=$1
            """, email,
        )

    async def by_id(self, user: UUID):
        return await self.pool.fetchrow("SELECT * FROM users WHERE id = $1", user)

    async def create(self, connection, username: str, email: str, password: str | None, verified: bool = False):
        await connection.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 6))", email)
        await connection.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 7))", username)
        if await connection.fetchval(
            "SELECT EXISTS (SELECT FROM users WHERE lower(email) = $1 OR lower(login) = $2)", email, username,
        ):
            raise AccountAlreadyExists
        return await connection.fetchrow(
            """
            INSERT INTO users (login, email, password_hash, email_verified_at)
            VALUES ($1, $2, $3, CASE WHEN $4::bool THEN now() END) RETURNING *
            """,
            username, email, password, verified,
        )

    async def put_session(self, connection, digest: str, user: UUID, days: int):
        await connection.execute(
            """
            INSERT INTO account_sessions (token_hash, user_id, expires_at)
            VALUES ($1, $2, now() + $3::int * interval '1 day')
            """,
            digest, user, days,
        )

    async def session(self, digest: str):
        return await self.pool.fetchrow(
            """
            SELECT u.*, s.created_at AS signed_in_at FROM account_sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = $1 AND s.expires_at > now()
            """,
            digest,
        )

    async def revoke(self, digest: str):
        await self.pool.execute("DELETE FROM account_sessions WHERE token_hash = $1", digest)

    async def issue_challenge(self, user: UUID, purpose: str, digest: str, minutes: int) -> bool:
        return bool(await self.pool.fetchval(
            """
            INSERT INTO account_challenges (user_id, purpose, digest, expires_at, attempts)
            VALUES ($1, $2, $3, now() + $4::int * interval '1 minute', 5)
            ON CONFLICT (user_id, purpose) DO UPDATE
            SET digest = excluded.digest, expires_at = excluded.expires_at,
                attempts = excluded.attempts, issued_at = now()
            WHERE account_challenges.issued_at <= now() - interval '1 minute'
            RETURNING true
            """,
            user, purpose, digest, minutes,
        ))

    async def challenge(self, connection, user: UUID, purpose: str):
        return await connection.fetchrow(
            """
            SELECT digest FROM account_challenges WHERE user_id = $1 AND purpose = $2
                AND expires_at > now() AND attempts > 0 FOR UPDATE
            """,
            user, purpose,
        )

    async def consume_challenge(self, connection, user: UUID, purpose: str, matched: bool):
        query = (
            "DELETE FROM account_challenges WHERE user_id = $1 AND purpose = $2"
            if matched else
            "UPDATE account_challenges SET attempts = attempts - 1 WHERE user_id = $1 AND purpose = $2"
        )
        await connection.execute(query, user, purpose)

    async def verify(self, connection, user: UUID):
        await connection.execute(
            "UPDATE users SET email_verified_at = now(), updated_at = now() WHERE id = $1", user
        )

    async def change_password(self, connection, user: UUID, digest: str):
        await connection.execute(
            "UPDATE users SET password_hash = $2, updated_at = now() WHERE id = $1", user, digest
        )
        await connection.execute("DELETE FROM account_sessions WHERE user_id = $1", user)

    async def lock_account(self, connection, user: UUID):
        return await connection.fetchrow("SELECT * FROM users WHERE id = $1 FOR UPDATE", user)

    async def identities(self, user: UUID):
        return await self.pool.fetch(
            "SELECT issuer, provider FROM account_identities WHERE user_id = $1 ORDER BY provider", user
        )

    async def identity_user(self, connection, issuer: str, subject: str):
        # Serialize sign-in and linking for the same provider identity, even before it exists.
        await connection.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 5))", f"{issuer}\n{subject}")
        return await connection.fetchval(
            "SELECT user_id FROM account_identities WHERE issuer = $1 AND subject = $2", issuer, subject
        )

    async def link(self, connection, user: UUID, issuer: str, subject: str, provider: str):
        await connection.execute(
            "INSERT INTO account_identities (user_id, issuer, subject, provider) VALUES ($1, $2, $3, $4)",
            user, issuer, subject, provider,
        )

    async def unlink(self, user: UUID, provider: str, usable_providers: list[str]) -> bool:
        async with self.transaction() as connection:
            account = await self.lock_account(connection, user)
            if not account:
                return False
            another = await connection.fetchval(
                """
                SELECT EXISTS (SELECT FROM account_identities
                WHERE user_id = $1 AND provider != $2 AND provider = ANY($3::text[]))
                """, user, provider, usable_providers,
            )
            if not account["password_hash"] and not another:
                return False
            return bool(await connection.fetchval(
                "DELETE FROM account_identities WHERE user_id = $1 AND provider = $2 RETURNING true",
                user, provider,
            ))

    async def put_oidc_request(self, digest, provider, verifier, nonce, session, user, return_to):
        await self.pool.execute(
            """
            INSERT INTO oidc_requests (state_hash, provider, verifier, nonce, session_hash, user_id, return_to, expires_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, now() + interval '10 minutes')
            """, digest, provider, verifier, nonce, session, user, return_to,
        )

    async def take_oidc_request(self, digest, provider, session):
        return await self.pool.fetchrow(
            """
            DELETE FROM oidc_requests WHERE state_hash = $1 AND provider = $2
                AND session_hash IS NOT DISTINCT FROM $3 AND expires_at > now()
            RETURNING *
            """, digest, provider, session,
        )

    async def allow(self, bucket: str, limit: int, minutes: int) -> bool:
        return bool(await self.pool.fetchval(
            """
            INSERT INTO auth_rate_limits (bucket, requests, expires_at)
            VALUES ($1, 1, now() + $3::int * interval '1 minute')
            ON CONFLICT (bucket) DO UPDATE SET requests =
                CASE WHEN auth_rate_limits.expires_at <= now() THEN 1 ELSE auth_rate_limits.requests + 1 END,
                expires_at = CASE WHEN auth_rate_limits.expires_at <= now()
                    THEN excluded.expires_at ELSE auth_rate_limits.expires_at END
            WHERE auth_rate_limits.expires_at <= now() OR auth_rate_limits.requests < $2
            RETURNING true
            """, bucket, limit, minutes,
        ))
