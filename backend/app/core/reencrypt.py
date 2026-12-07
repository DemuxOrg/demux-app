"""Re-encrypt every stored value with the current DATA_ENCRYPTION_KEY (key rotation).

Rotation (docs/DATA_SECURITY.md, "Rotating the key"):
1. Move the current key to DATA_ENCRYPTION_OLD_KEYS and put a new one in
   DATA_ENCRYPTION_KEY, on the API and the worker; restart them. New writes use the new
   key; values under the old one still read.
2. `make reencrypt` (or `python -m app.core.reencrypt` in the backend container): rewrites
   every value still under an old key. Safe to run while the app is up (each batch of
   rows is locked while it is rewritten, then committed) and to run again.
3. Remove the old key from DATA_ENCRYPTION_OLD_KEYS; restart.

Logs counts only, never values.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.core import crypto
from app.models import Change, MailConnection, Run, Snapshot, Workspace

logger = logging.getLogger(__name__)

MODELS = (Workspace, Run, Change, Snapshot, MailConnection)
BATCH = 200


async def reencrypt(
    session: AsyncSession, commit: Callable[[], Awaitable[None]] | None = None
) -> dict[str, int]:
    """Values rewritten per table.

    `commit` runs after every batch, which releases that batch's row locks: without it
    the whole run is one transaction that keeps every row it has touched locked until
    the end, and the app's syncs and edits wait on it. Without `commit`, the caller
    commits (tests run inside a transaction they roll back)."""
    out: dict[str, int] = {}
    for model in MODELS:
        fields: dict[str, crypto.sealed] = model.__sealed__  # type: ignore[attr-defined]
        loaded = {d.column for d in fields.values()} | {d.owner for d in fields.values()}
        options = load_only(*(getattr(model, name) for name in loaded))
        count, after = 0, None
        while True:
            q = select(model).options(options).order_by(model.id).limit(BATCH).with_for_update()
            if after is not None:
                q = q.where(model.id > after)
            rows = list(await session.scalars(q))
            if not rows:
                break
            for obj in rows:
                for name, desc in fields.items():
                    blob = getattr(obj, desc.column)
                    if blob is not None and not crypto.is_current(blob):
                        setattr(obj, name, getattr(obj, name))  # old key in, current key out
                        count += 1
            await session.flush()
            after = rows[-1].id  # read before a commit expires the rows
            if commit is not None:
                await commit()
        out[model.__tablename__] = count
    return out


async def main() -> None:
    from app.core.config import settings
    from app.core.logging import setup_logging
    from app.db.session import SessionLocal

    setup_logging(settings.ENV, settings.LOG_LEVEL)
    async with SessionLocal() as session:
        counts = await reencrypt(session, commit=session.commit)
    logger.info("re-encrypted with the current key: %s", counts)
    print(f"re-encrypted with the current key: {counts}")


if __name__ == "__main__":
    asyncio.run(main())
