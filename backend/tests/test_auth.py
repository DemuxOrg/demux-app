"""Auth: better-auth session cookie lookup, OAuth state, token crypto, `/me`.

Mail connections (Gmail and Outlook OAuth, per workspace) are in test_mailboxes.py."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.auth.crypto import decrypt, encrypt
from app.auth.session import check_state, make_state
from app.core.config import Env, settings
from app.models.access import AccessGrant
from app.models.auth import AuthSession
from app.models.user import User
from app.services.workspaces import month_bounds

COOKIE = "demux.session_token"


async def _signed_in_user(session, email, *, verified=True, expires_in=timedelta(days=1), **kw):
    """A user with a live session cookie and free access (as if they had paid)."""
    user = User(email=email, email_verified=verified, **kw)
    session.add_all([user, AccessGrant(email=email)])
    await session.flush()
    token = uuid.uuid4().hex
    session.add(
        AuthSession(user_id=user.id, token=token, expires_at=datetime.now(UTC) + expires_in)
    )
    await session.flush()
    return user, f"{token}.c2lnbmF0dXJl"


def test_token_encryption_roundtrip():
    enc = encrypt("ya29.secret")
    assert enc != "ya29.secret" and decrypt(enc) == "ya29.secret"


def test_state_tokens():
    nonce, state = make_state()
    assert check_state(state, nonce)
    assert not check_state(state, "other")
    assert not check_state(state + "x", nonce)
    assert not check_state(state, None)


async def test_session_cookie_resolves_user(client, session):
    _, cookie = await _signed_in_user(
        session, "login@x.example", name="Rana Haddad", first_name="Rana", last_name="Haddad"
    )
    client.cookies.set(COOKIE, cookie)
    me = (await client.get("/api/v1/me")).json()
    _, next_month = month_bounds(datetime.now(UTC))
    assert me == {
        "email": "login@x.example",
        "name": "Rana Haddad",
        "first_name": "Rana",
        "last_name": "Haddad",
        "mailboxes": [],
        "mail_providers": ["gmail"],
        "sample_mailbox": False,
        "is_admin": False,
        "access": {"status": "grant", "ends_at": None, "subscribe_url": None},
        "new_workspaces": {
            "limit": 5,
            "used": 0,
            "remaining": 5,
            "resets_at": next_month.isoformat().replace("+00:00", "Z"),
        },
    }


async def test_one_account_per_email_whatever_its_case(session):
    """better-auth stores emails lowercased; the index refuses another case anyway."""
    from sqlalchemy.exc import IntegrityError

    session.add(User(email="same@x.example", email_verified=True))
    await session.flush()
    async with session.begin_nested():
        session.add(User(email="Same@X.example", email_verified=True))
        with pytest.raises(IntegrityError):
            await session.flush()


@pytest.mark.parametrize("kw", [{"verified": False}, {"expires_in": timedelta(seconds=-1)}])
async def test_unverified_or_expired_session_is_401(client, session, kw):
    _, cookie = await _signed_in_user(session, "late@x.example", **kw)
    client.cookies.set(COOKIE, cookie)
    assert (await client.get("/api/v1/me")).status_code == 401


async def test_401_without_session_outside_test_env(client, monkeypatch):
    monkeypatch.setattr(settings, "ENV", Env.DEV)
    resp = await client.get("/api/v1/me")
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "unauthorized"
    client.cookies.set(COOKIE, "garbage.sig")
    assert (await client.get("/api/v1/workspaces")).status_code == 401


async def test_update_me_sets_first_and_last_name(client, session):
    user, cookie = await _signed_in_user(session, "login@x.example", name="login")
    client.cookies.set(COOKIE, cookie)
    resp = await client.patch("/api/v1/me", json={"first_name": " Rana ", "last_name": "Haddad"})
    assert resp.status_code == 200
    assert resp.json()["first_name"] == "Rana" and resp.json()["last_name"] == "Haddad"
    await session.refresh(user)
    assert user.name == "Rana Haddad"


@pytest.mark.parametrize(
    "body", [{"first_name": "  ", "last_name": "Haddad"}, {"first_name": "Rana"}]
)
async def test_update_me_needs_both_names(client, session, body):
    _, cookie = await _signed_in_user(session, "login@x.example")
    client.cookies.set(COOKIE, cookie)
    resp = await client.patch("/api/v1/me", json=body)
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "validation_error"
