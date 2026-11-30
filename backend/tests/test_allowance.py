"""The monthly allowance of new workspaces: 5 per calendar month (UTC), counted from
`workspace_creations`, so deleting a workspace doesn't give its slot back. Support can
give extra for the current month from /admin."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.models import User, WorkspaceAllowanceGrant, WorkspaceCreation
from app.services.workspaces import NEW_WORKSPACES_PER_MONTH, month_bounds, monthly_allowance

URL = "/api/v1/workspaces"
BODY = {"prompt": "Track my invoices"}


async def _allowance(client) -> dict:
    return (await client.get("/api/v1/me")).json()["new_workspaces"]


async def test_deleting_and_creating_again_stops_after_five(client):
    for i in range(NEW_WORKSPACES_PER_MONTH):
        ws = (await client.post(URL, json=BODY)).json()
        assert (await client.delete(f"{URL}/{ws['id']}")).status_code == 204
        left = await _allowance(client)
        assert (left["used"], left["remaining"]) == (i + 1, NEW_WORKSPACES_PER_MONTH - i - 1)

    resp = await client.post(URL, json=BODY)
    assert resp.status_code == 409
    error = resp.json()["error"]
    assert error["code"] == "monthly_limit_reached"
    assert "support@usedemux.com" in error["message"]
    assert (await client.get(URL)).json() == []  # nothing was created


async def test_last_months_workspaces_dont_count(client, session, dev_user):
    start, _ = month_bounds(datetime.now(UTC))
    session.add_all(
        WorkspaceCreation(user_id=dev_user.id, created_at=start - timedelta(days=d))
        for d in range(1, 8)
    )
    await session.flush()
    assert (await _allowance(client))["remaining"] == NEW_WORKSPACES_PER_MONTH
    assert (await client.post(URL, json=BODY)).status_code == 201


async def test_the_allowance_is_per_user(client, other_client, session, dev_user):
    session.add_all(WorkspaceCreation(user_id=dev_user.id) for _ in range(NEW_WORKSPACES_PER_MONTH))
    await session.flush()
    assert (await client.post(URL, json=BODY)).status_code == 409
    assert (await _allowance(other_client))["remaining"] == NEW_WORKSPACES_PER_MONTH
    assert (await other_client.post(URL, json=BODY)).status_code == 201


def test_month_bounds_roll_over_the_year():
    start, end = month_bounds(datetime(2026, 12, 31, 23, 59, tzinfo=UTC))
    assert (start, end) == (datetime(2026, 12, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC))
    start, end = month_bounds(datetime(2027, 2, 1, tzinfo=UTC))
    assert (start, end) == (datetime(2027, 2, 1, tzinfo=UTC), datetime(2027, 3, 1, tzinfo=UTC))


async def test_resets_on_the_first_of_next_month(session, dev_user):
    allowance = await monthly_allowance(session, dev_user.id, datetime(2026, 11, 30, tzinfo=UTC))
    assert allowance.resets_at == datetime(2026, 12, 1, tzinfo=UTC)


# ------------------------------------------------------------------ extra from support


@pytest.fixture
def dev_is_admin(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_EMAILS", "dev@demux.local")


async def _use_all(session, user_id) -> None:
    session.add_all(WorkspaceCreation(user_id=user_id) for _ in range(NEW_WORKSPACES_PER_MONTH))
    await session.flush()


async def _other_user(session) -> User:
    return await session.scalar(select(User).where(User.email == "other@demux.local"))


async def test_support_gives_more_for_this_month(client, other_client, session, dev_is_admin):
    """An admin lifts another user's allowance; that user can create again."""
    other_user = await _other_user(session)
    await _use_all(session, other_user.id)
    assert (await other_client.post(URL, json=BODY)).status_code == 409

    resp = await client.post(f"/api/v1/admin/users/{other_user.id}/allowance", json={})
    assert resp.status_code == 200
    assert resp.json() | {"resets_at": None} == {
        "limit": 10,
        "used": 5,
        "remaining": 5,
        "extra": 5,
        "resets_at": None,
    }
    assert (await _allowance(other_client))["limit"] == 10
    assert (await other_client.post(URL, json=BODY)).status_code == 201
    detail = (await client.get(f"/api/v1/admin/users/{other_user.id}")).json()
    assert (detail["allowance"]["used"], detail["allowance"]["extra"]) == (6, 5)


async def test_extra_is_for_this_month_only(session, dev_user):
    start, _ = month_bounds(datetime.now(UTC))
    last_month = (start - timedelta(days=1)).replace(day=1).date()
    session.add(WorkspaceAllowanceGrant(user_id=dev_user.id, month=last_month, extra=20))
    await session.flush()
    allowance = await monthly_allowance(session, dev_user.id)
    assert (allowance.limit, allowance.extra) == (NEW_WORKSPACES_PER_MONTH, 0)


async def test_only_admins_give_more(other_client, dev_user):
    resp = await other_client.post(f"/api/v1/admin/users/{dev_user.id}/allowance", json={})
    assert resp.status_code == 404


async def test_giving_more_checks_the_user_and_the_amount(client, dev_is_admin, dev_user):
    unknown = await client.post(f"/api/v1/admin/users/{uuid.uuid4()}/allowance", json={})
    assert unknown.status_code == 404
    for bad in (0, 51):
        resp = await client.post(
            f"/api/v1/admin/users/{dev_user.id}/allowance", json={"extra": bad}
        )
        assert resp.status_code == 422
    assert (await _allowance(client))["limit"] == NEW_WORKSPACES_PER_MONTH
