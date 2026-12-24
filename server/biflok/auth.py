"""Local accounts and expiring admin sessions."""

import asyncio
from collections import OrderedDict, deque
import hashlib
import os
import secrets
from time import monotonic
from typing import Annotated
from uuid import uuid4

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from .env_aliases import resolve_setting

COOKIE = "biflok_session"
SESSION_SECONDS = 30 * 24 * 60 * 60
RENEW_SECONDS = SESSION_SECONDS // 2
INVITE_SECONDS = 24 * 60 * 60
passwords = PasswordHasher()


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def set_session_cookie(request: Request, response: Response, token: str) -> None:
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True,
                        secure=request.app.state.settings.secure_cookie, samesite="strict",
                        path="/admin/api")


def session_tokens(request: Request) -> list[str]:
    """The valid-length session token presented in the canonical cookie."""
    token = request.cookies.get(COOKIE)
    return [token] if token and len(token) == 43 else []


def session_token(request: Request) -> str:
    """The first session token a browser presented, or an empty string."""
    tokens = session_tokens(request)
    return tokens[0] if tokens else ""


async def bootstrap_admin(engine: AsyncEngine) -> None:
    username = resolve_setting(os.environ, "ADMIN_USER", "admin") or ""
    async with engine.begin() as connection:
        exists = await connection.scalar(text("""
            SELECT 1 FROM local_users WHERE role = 'admin' AND password_hash IS NOT NULL LIMIT 1
        """))
        if exists:
            return
        password = resolve_setting(os.environ, "ADMIN_PASSWORD", "") or ""
        if len(password) < 16:
            raise RuntimeError("Set BIFLOK_ADMIN_PASSWORD to at least 16 characters for first startup")
        hashed = await asyncio.to_thread(passwords.hash, password)
        await connection.execute(text("""
            INSERT INTO local_users (username, password_hash, role)
            VALUES (:username, :hashed, 'admin') ON CONFLICT (username) DO NOTHING
        """), {"username": username, "hashed": hashed})


# Wrong passwords for one name from one address, before that pair has to wait.
MAX_FAILURES = 10
FAILURE_WINDOW_SECONDS = 300.0
MAX_TRACKED = 1000


def recent_failures(request: Request, key: tuple[str, str]) -> deque[float]:
    tracked = getattr(request.app.state, "login_failures", None)
    if tracked is None:
        tracked = request.app.state.login_failures = OrderedDict()
    times = tracked.setdefault(key, deque(maxlen=MAX_FAILURES))
    tracked.move_to_end(key)
    while len(tracked) > MAX_TRACKED:
        tracked.popitem(last=False)
    while times and monotonic() - times[0] > FAILURE_WINDOW_SECONDS:
        times.popleft()
    return times


async def login(request: Request, response: Response, username: str, password: str) -> dict:
    """Sign in. Ten wrong passwords in five minutes make that name wait, right password or not."""
    failures = recent_failures(request, (username.casefold(), request.client.host if request.client else ""))
    if len(failures) >= MAX_FAILURES:
        raise HTTPException(429, "Too many wrong passwords. Try again in a few minutes.")
    try:
        found = await check_login(request, response, username, password)
    except HTTPException as error:
        if error.status_code == 401:
            failures.append(monotonic())
        raise
    failures.clear()
    return found


async def check_login(request: Request, response: Response, username: str, password: str) -> dict:
    engine = request.app.state.db
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT username, role, password_hash FROM local_users
            WHERE username = :username AND password_hash IS NOT NULL
        """), {"username": username})).mappings().one_or_none()

    hashed = row["password_hash"] if row else request.app.state.dummy_password_hash
    try:
        async with asyncio.timeout(2):
            async with request.app.state.password_slots:
                await asyncio.to_thread(passwords.verify, hashed, password)
    except VerificationError:
        raise HTTPException(401, "Invalid username or password") from None
    except TimeoutError:
        raise HTTPException(429, "Too many sign-in requests. Try again shortly.") from None
    if row is None:
        raise HTTPException(401, "Invalid username or password")

    token = secrets.token_urlsafe(32)
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM admin_sessions WHERE expires_at <= now()"))
        await connection.execute(text("""
            INSERT INTO admin_sessions (token_hash, username, expires_at)
            VALUES (:token, :username, now() + make_interval(secs => :seconds))
        """), {"token": digest(token), "username": username, "seconds": SESSION_SECONDS})
    set_session_cookie(request, response, token)
    return {"username": row["username"], "role": row["role"]}


async def session_user(request: Request, response: Response) -> dict:
    """The account signed in to this browser, holding its session open as it is used.

    Once half of a session's life is gone, using it stretches it back to the full length,
    so an account that comes back at least every two weeks never signs in again.
    """
    tokens = session_tokens(request)
    if tokens:
        engine = request.app.state.db
        for token in tokens:
            async with engine.connect() as connection:
                row = (await connection.execute(text("""
                    SELECT username, role, expires_at <= now() + make_interval(secs => :renew) AS due
                    FROM admin_sessions JOIN local_users USING (username)
                    WHERE token_hash = :token AND expires_at > now()
                """), {"token": digest(token), "renew": RENEW_SECONDS})).mappings().one_or_none()
            if row:
                if row["due"]:
                    async with engine.begin() as connection:
                        await connection.execute(text("""
                            UPDATE admin_sessions SET expires_at = now() + make_interval(secs => :seconds)
                            WHERE token_hash = :token AND expires_at > now()
                        """), {"token": digest(token), "seconds": SESSION_SECONDS})
                    set_session_cookie(request, response, token)
                return {"username": row["username"], "role": row["role"]}
    raise HTTPException(401, "Sign in to continue")


async def user_for_token(engine: AsyncEngine, token: str) -> dict | None:
    """The account behind a session token, or None; never renews it (WebSockets have no reply).

    The same lookup as :func:`session_user`, for routes such as the phone's desktop socket
    that read the cookie themselves.
    """
    if not token or len(token) != 43:
        return None
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT username, role FROM admin_sessions JOIN local_users USING (username)
            WHERE token_hash = :token AND expires_at > now()
        """), {"token": digest(token)})).mappings().one_or_none()
    return {"username": row["username"], "role": row["role"]} if row else None


async def require_admin(user: Annotated[dict, Depends(session_user)]) -> dict:
    if user["role"] != "admin":
        raise HTTPException(403, "Administrator access required")
    return user


async def logout(request: Request, response: Response) -> dict:
    tokens = session_tokens(request)
    if tokens:
        async with request.app.state.db.begin() as connection:
            for token in tokens:
                await connection.execute(text("DELETE FROM admin_sessions WHERE token_hash = :token"),
                                         {"token": digest(token)})
    response.delete_cookie(COOKIE, path="/admin/api")
    return {"signed_out": True}


ACCOUNT_SELECT = """
    SELECT u.username, u.role, u.invite_expires_at,
        CASE WHEN u.password_hash IS NOT NULL THEN 'active'
             WHEN u.invite_expires_at > now() THEN 'pending'
             ELSE 'expired' END AS status,
        i.person_key, p.display_name AS person_name
    FROM local_users u
    LEFT JOIN person_identities i ON i.kind = 'console_user' AND i.value = u.username
    LEFT JOIN people p ON p.key = i.person_key
"""


async def list_accounts(engine: AsyncEngine) -> list[dict]:
    async with engine.connect() as connection:
        rows = (await connection.execute(text(ACCOUNT_SELECT + " ORDER BY u.username"))).mappings()
        return [dict(row) for row in rows]


async def update_account(engine: AsyncEngine, username: str, *, role: str,
                         person_key: str | None = None) -> dict:
    """Change an account's access and the person it signs in as.

    The role and the link are written together, so a refused change leaves both as
    they were. Biflok keeps at least one active full access account to sign in with.
    """
    async with engine.begin() as connection:
        account = (await connection.execute(text("""
            SELECT role, password_hash IS NOT NULL AS active FROM local_users
            WHERE username = :username FOR UPDATE
        """), {"username": username})).mappings().one_or_none()
        if account is None:
            raise HTTPException(404, "Account not found")
        if account["role"] == "admin" and role != "admin" and account["active"]:
            admins = await connection.scalar(text("""
                SELECT count(*) FROM local_users WHERE role = 'admin' AND password_hash IS NOT NULL
            """))
            if admins <= 1:
                raise HTTPException(409, "Biflok needs at least one full access account.")
        if person_key is not None and not await connection.scalar(text("""
            SELECT 1 FROM people WHERE key = :key FOR UPDATE
        """), {"key": person_key}):
            raise HTTPException(404, "Person not found")
        await connection.execute(text("UPDATE local_users SET role = :role WHERE username = :username"),
                                 {"username": username, "role": role})
        await connection.execute(text("""
            DELETE FROM person_identities WHERE kind = 'console_user' AND value = :username
        """), {"username": username})
        if person_key is not None:
            await connection.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust)
                VALUES (:key, 'console_user', :username, 'verified')
            """), {"key": person_key, "username": username})
        row = (await connection.execute(text(ACCOUNT_SELECT + " WHERE u.username = :username"),
                                        {"username": username})).mappings().one()
        return dict(row)


async def invite_account(engine: AsyncEngine, username: str, role: str, *,
                         person_key: str | None = None) -> dict:
    """Invite a sign-in name, optionally linking it to an existing person first.

    The link is written after the account row and in the same transaction, so a refused
    invite (an active password) leaves both the account and the identity as they were.
    Accepting an invite that is already linked gives provision_person nothing to create.
    """
    token = secrets.token_urlsafe(32)
    async with engine.begin() as connection:
        if person_key is not None and not await connection.scalar(text("""
            SELECT 1 FROM people WHERE key = :key
        """), {"key": person_key}):
            raise HTTPException(404, "Person not found")
        expires_at = await connection.scalar(text("""
            INSERT INTO local_users (username, role, invite_hash, invite_expires_at)
            VALUES (:username, :role, :token, now() + make_interval(secs => :seconds))
            ON CONFLICT (username) DO UPDATE SET
                role = excluded.role, invite_hash = excluded.invite_hash,
                invite_expires_at = excluded.invite_expires_at
            WHERE local_users.password_hash IS NULL
            RETURNING invite_expires_at
        """), {"username": username, "role": role, "token": digest(token), "seconds": INVITE_SECONDS})
        if expires_at is None:
            raise HTTPException(409, "That username already has an active account.")
        if person_key is not None:
            await connection.execute(text("""
                INSERT INTO person_identities (person_key, kind, value, trust)
                VALUES (:person_key, 'console_user', :username, 'verified')
                ON CONFLICT (kind, value) DO UPDATE SET person_key = excluded.person_key
            """), {"person_key": person_key, "username": username})
    return {"token": token, "invite_expires_at": expires_at, "username": username,
            "person_key": person_key}


async def accept_invite(request: Request, token: str, password: str) -> dict:
    engine = request.app.state.db
    params = {"token": digest(token)}
    expired = "This invite link is invalid, expired or already used."
    async with engine.connect() as connection:
        valid = await connection.scalar(text("""
            SELECT 1 FROM local_users WHERE invite_hash = :token AND invite_expires_at > now()
        """), params)
    if not valid:
        raise HTTPException(410, expired)

    slots = request.app.state.password_slots
    try:
        async with asyncio.timeout(2):
            await slots.acquire()
    except TimeoutError:
        raise HTTPException(429, "Too many sign-in requests. Try again shortly.") from None
    try:
        hashed = await asyncio.to_thread(passwords.hash, password)
    finally:
        slots.release()

    async with engine.begin() as connection:
        account = (await connection.execute(text("""
            UPDATE local_users SET password_hash = :hashed, invite_hash = NULL, invite_expires_at = NULL
            WHERE invite_hash = :token AND invite_expires_at > now()
            RETURNING username, role
        """), {**params, "hashed": hashed})).mappings().one_or_none()
        if account is None:
            raise HTTPException(410, expired)
        username = account["username"]
        if account["role"] == "viewer":
            await provision_person(connection, username)
    return {"username": username}


async def provision_person(connection, username: str) -> None:
    """Give new Basic accounts an isolated profile unless already linked by an admin."""
    params = {"key": f"account-{uuid4().hex}", "username": username}
    await connection.execute(text("""
        INSERT INTO people (key, display_name, kind)
        SELECT :key, left(:username, 128), 'guest'
        WHERE NOT EXISTS (
            SELECT 1 FROM person_identities WHERE kind = 'console_user' AND value = :username
        )
    """), params)
    linked = await connection.scalar(text("""
        INSERT INTO person_identities (person_key, kind, value, trust)
        SELECT key, 'console_user', :username, 'verified' FROM people WHERE key = :key
        ON CONFLICT (kind, value) DO NOTHING RETURNING person_key
    """), params)
    if linked is None:
        await connection.execute(text("DELETE FROM people WHERE key = :key"), params)
