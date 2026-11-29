"""Check a connected inbox (Gmail or Outlook) end to end. Prints counts only, never content.

Connect the inbox in the app first (Create workspace → Continue with Google / Microsoft),
then, with the address it reads:

cd backend && PYTHONPATH=. uv run python scripts/mail_smoke.py usedemux@outlook.com "invoice"
(Docker: docker compose exec backend python scripts/mail_smoke.py usedemux@outlook.com invoice)

It runs what a build and a sync do: a search over the last LOOKBACK_DAYS, the combined search
of several queries, reading the newest thread, and counting yesterday's received mail.
"""

import asyncio
import sys
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.core.config import settings
from app.db.session import SessionLocal
from app.models.connection import MailConnection
from app.services import connections


async def main(email: str, query: str) -> None:
    async with SessionLocal() as s:
        conn = await s.scalar(
            select(MailConnection)
            .where(MailConnection.email == email, MailConnection.refresh_token_enc.is_not(None))
            .order_by(MailConnection.needs_reconnect, MailConnection.updated_at.desc())
            .limit(1)
        )
    if conn is None:
        raise SystemExit(f"no connected inbox {email!r}: connect it at http://localhost:3000")
    print(f"{conn.provider.label} inbox, workspace: {conn.workspace_id or 'next workspace'}")
    box = connections.open_mailbox(connections.ConnectionRef(conn.id, conn.provider))
    days = settings.LOOKBACK_DAYS
    since = datetime.now(UTC) - timedelta(days=days)
    try:
        ids = await box.search_ids(query, max_results=200, after=since)
        more = "+" if len(ids) == 200 else ""
        print(f"threads matching {query!r} ({days} days): {len(ids)}{more}")
        both = await box.search_ids_any([query, "newsletter OR receipt"], 200, since)
        print(f"threads matching it OR 'newsletter OR receipt': {len(both)}")
        hits = await box.search(query, max_results=5, after=since)
        print(f"summaries: {[h.message_count for h in hits]} messages per thread")
        if ids:
            thread = await box.get_thread(ids[0])
            chars = sum(len(m.body) for m in thread.messages)
            files = sum(len(m.attachments) for m in thread.messages)
            print(
                f"newest thread: {len(thread.messages)} messages, {chars} body chars, "
                f"{files} attachments"
            )
        day = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        print(f"received yesterday: {await box.count_received(day - timedelta(days=1), day)}")
        print("ok")
    finally:
        await box.aclose()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "invoice"))
