"""Mail volume per user (admin usage stats), counted from message ids only.

The worker calls `missing_days` then `save_count` about once an hour. Each user gets one
row per finished UTC day (`date`), covering the last `BACKFILL_DAYS` days, so a newly
connected user has a 7-day average at once and a worker outage leaves no hole. A user's
count is the sum over their distinct mailboxes (Gmail and Outlook alike; an account two
workspaces both read is counted once).
"""

import uuid
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.connection import MailConnection
from app.models.usage import MailboxDailyStat
from app.services.connections import ConnectionRef

BACKFILL_DAYS = 7


def day_bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time.min, tzinfo=UTC)
    return start, start + timedelta(days=1)


async def _mailboxes(session: AsyncSession) -> dict[uuid.UUID, list[ConnectionRef]]:
    """Each user's readable mailboxes, one connection per distinct account."""
    rows = await session.execute(
        select(
            MailConnection.user_id,
            MailConnection.id,
            MailConnection.provider,
            MailConnection.account_id,
        )
        .where(
            MailConnection.refresh_token_enc.is_not(None),
            MailConnection.needs_reconnect.is_(False),
        )
        .order_by(MailConnection.created_at)
    )
    out: dict[uuid.UUID, list[ConnectionRef]] = {}
    seen: set[tuple] = set()
    for user_id, conn_id, provider, account_id in rows:
        if (user_id, provider, account_id) in seen:
            continue
        seen.add((user_id, provider, account_id))
        out.setdefault(user_id, []).append(ConnectionRef(conn_id, provider))
    return out


async def missing_days(
    session: AsyncSession, today: date | None = None
) -> list[tuple[uuid.UUID, list[ConnectionRef], list[date]]]:
    """(user, their mailboxes, days to count) for every user with a readable mailbox."""
    today = today or datetime.now(UTC).date()
    days = [today - timedelta(days=i) for i in range(1, BACKFILL_DAYS + 1)]
    boxes = await _mailboxes(session)
    users = list(boxes)
    if not users:
        return []
    have: dict[uuid.UUID, set[date]] = {}
    for user_id, day in await session.execute(
        select(MailboxDailyStat.user_id, MailboxDailyStat.date).where(
            MailboxDailyStat.user_id.in_(users), MailboxDailyStat.date >= days[-1]
        )
    ):
        have.setdefault(user_id, set()).add(day)
    out = []
    for user_id in users:
        todo = [d for d in days if d not in have.get(user_id, set())]
        if todo:
            out.append((user_id, boxes[user_id], todo))
    return out


async def save_count(session: AsyncSession, user_id: uuid.UUID, day: date, count: int) -> None:
    stmt = insert(MailboxDailyStat).values(user_id=user_id, date=day, messages_received=count)
    await session.execute(
        stmt.on_conflict_do_update(
            index_elements=["user_id", "date"], set_={"messages_received": count}
        )
    )
