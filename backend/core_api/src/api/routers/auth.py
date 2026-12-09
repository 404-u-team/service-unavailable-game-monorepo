from typing import Annotated
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse

from src.api.routers.dependencies import get_connection_pool
from src.api.schemas import EmailRequest, LoginRequest, PasswordRequest, ProviderView, RegisterRequest, ResetPasswordRequest, UserResponse, VerifyEmailRequest
from src.config import settings
from src.repositories.users import UserRepository
from src.services import oidc
from src.services.auth import AuthError, AuthService, OIDC_COOKIE, SESSION_COOKIE, recent, token_hash

router = APIRouter(prefix="/auth", tags=["auth"])


def get_auth_service(pool: asyncpg.Pool = Depends(get_connection_pool)) -> AuthService:
    return AuthService(UserRepository(pool))


Service = Annotated[AuthService, Depends(get_auth_service)]


def auth_error(error: AuthError):
    return HTTPException(error.status, str(error))


def cookie(response: Response, token: str) -> None:
    response.set_cookie(SESSION_COOKIE, token, httponly=True, secure=settings.game_cookie_secure,
                        samesite="lax", max_age=settings.refresh_token_expire_days * 86400)


def internal_return(next_view: str, save: UUID | None = None) -> str:
    if save:
        return f"/?view=account&save={save}"
    return "/?view=new&mode=online" if next_view == "new" else "/?view=account"


async def rate_limit(service: AuthService, namespace: str, identity: str, maximum: int, minutes: int):
    if not await service.repository.allow(token_hash(f"{namespace}:{identity.lower()}"), maximum, minutes):
        raise HTTPException(429, "Too many attempts. Try again later.")


async def require_account(request: Request, service: Service):
    account = await service.session(request.cookies.get(SESSION_COOKIE))
    if not account:
        raise HTTPException(401, "Sign in to continue.")
    return account


@router.get("/providers", response_model=list[ProviderView])
async def providers():
    return [ProviderView(key=key, name=provider.name) for key, provider in settings.oidc_providers.items()]


@router.get("/me", response_model=UserResponse | None)
async def me(request: Request, service: Service):
    account = await service.session(request.cookies.get(SESSION_COOKIE))
    return await service.profile(account) if account else None


@router.post("/register", response_model=UserResponse, status_code=201)
async def register(body: RegisterRequest, request: Request, response: Response, service: Service):
    await rate_limit(service, "register", str(body.email), 4, 15)
    try:
        account, token = await service.register(body.username, str(body.email), body.password)
    except AuthError as error:
        raise auth_error(error) from error
    if previous := request.cookies.get(SESSION_COOKIE):
        await service.repository.revoke(token_hash(previous))
    cookie(response, token)
    return await service.profile(account)


@router.post("/login", response_model=UserResponse)
async def login(body: LoginRequest, request: Request, response: Response, service: Service):
    await rate_limit(service, "login", str(body.email), 12, 15)
    try:
        account, token = await service.login(str(body.email), body.password)
    except AuthError as error:
        raise auth_error(error) from error
    if previous := request.cookies.get(SESSION_COOKIE):
        await service.repository.revoke(token_hash(previous))
    cookie(response, token)
    return await service.profile(account)


@router.post("/logout")
async def logout(request: Request, response: Response, service: Service):
    if token := request.cookies.get(SESSION_COOKIE):
        await service.repository.revoke(token_hash(token))
    response.delete_cookie(SESSION_COOKIE)
    return {}


@router.post("/email/code")
async def email_code(request: Request, service: Service):
    account = await require_account(request, service)
    if not account["email_verified_at"]:
        try:
            await service.send_code(account, "verify")
        except AuthError as error:
            raise auth_error(error) from error
    return {}


@router.post("/email/verify", response_model=UserResponse)
async def email_verify(body: VerifyEmailRequest, request: Request, service: Service):
    account = await require_account(request, service)
    try:
        verified = await service.confirm(account, "verify", body.code)
    except AuthError as error:
        raise auth_error(error) from error
    return await service.profile(verified)


@router.post("/password/recover")
async def recover(body: EmailRequest, service: Service):
    await rate_limit(service, "recover", str(body.email), 5, 15)
    account = await service.repository.by_email(str(body.email))
    if account and account["email_verified_at"]:
        try:
            await service.send_code(account, "reset")
        except AuthError:
            # Keep the public response independent of the account and mail delivery.
            pass
    return {}


@router.post("/password/reset")
async def reset(body: ResetPasswordRequest, service: Service):
    await rate_limit(service, "reset", str(body.email), 8, 15)
    account = await service.repository.by_email(str(body.email))
    if not account:
        raise HTTPException(400, "The code is incorrect or expired.")
    try:
        await service.confirm(account, "reset", body.code, body.password)
    except AuthError as error:
        raise auth_error(error) from error
    return {}


@router.put("/password")
async def change_password(body: PasswordRequest, request: Request, response: Response, service: Service):
    account = await require_account(request, service)
    try:
        cookie(response, await service.set_password(account, body.password, body.current_password))
    except AuthError as error:
        raise auth_error(error) from error
    return {}


@router.delete("/providers/{key}")
async def unlink(key: str, request: Request, service: Service):
    account = await require_account(request, service)
    if not recent(account):
        raise HTTPException(403, "Sign in again before changing sign-in methods.")
    if not await service.repository.unlink(account["id"], key, list(settings.oidc_providers)):
        raise HTTPException(409, "Keep at least one sign-in method.")
    return {}


@router.get("/oidc/{key}")
async def oidc_start(key: str, request: Request, service: Service, next_view: str = "", save: UUID | None = None):
    return await oidc_redirect(key, request, service, internal_return(next_view, save), link=False)


@router.post("/oidc/{key}/link")
async def oidc_link(key: str, request: Request, service: Service):
    return await oidc_redirect(key, request, service, internal_return(""), link=True)


async def oidc_redirect(key: str, request: Request, service: AuthService, return_to: str, link: bool):
    session = request.cookies.get(SESSION_COOKIE)
    account = await service.session(session)
    try:
        state, location = await oidc.start(service, key, account, session, return_to, link)
    except AuthError as error:
        raise auth_error(error) from error
    redirect = RedirectResponse(location, status_code=303)
    redirect.set_cookie(OIDC_COOKIE, state, httponly=True, secure=settings.game_cookie_secure, samesite="lax",
                        max_age=600, path="/api/auth/oidc")
    return redirect


@router.get("/oidc/{key}/callback")
async def oidc_callback(key: str, request: Request, service: Service, state: str = "", code: str = ""):
    session = request.cookies.get(SESSION_COOKIE)
    try:
        token, location, account = await oidc.complete(
            service, key, state, code, request.cookies.get(OIDC_COOKIE) or "", await service.session(session), session
        )
        if not account["email_verified_at"]:
            if location == internal_return("new"):
                location = "/?view=account&next=new"
            try:
                await service.send_code(account, "verify")
            except AuthError:
                pass
        redirect = RedirectResponse(location, status_code=303)
        if token:
            if session:
                await service.repository.revoke(token_hash(session))
            cookie(redirect, token)
    except AuthError as error:
        reason = "link" if error.status == 409 else "failed"
        redirect = RedirectResponse(f"/?view=account&oidc_error={reason}", status_code=303)
    redirect.delete_cookie(OIDC_COOKIE, path="/api/auth/oidc")
    return redirect
