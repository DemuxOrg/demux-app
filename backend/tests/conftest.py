"""Pytest fixtures shared by all backend tests.

Responsible for:
- Pointing the app at the real Postgres test DB (`demux_test`), not SQLite, because we
  rely on JSONB and enums. Tables are created once per run from the models.
- Isolating each test in a transaction that is rolled back at the end (the app's
  commits only release a SAVEPOINT).
- `client`: an httpx AsyncClient talking to the app in-process, as the dev user.
- `other_client`: same, but authenticated as a different user (for isolation tests).
- Both test users have free access (an `access_grants` row each), like a paying
  customer; tests of the access gate itself remove it (`no_access`).
- Both start with a Gmail connected to their account, which their workspaces read; a
  test that needs Outlook too connects it (`add_mailbox`).
"""

import os

# Must be set before app modules are imported: tests run with ENV=test on the test DB.
os.environ.setdefault("FRONTEND_URL", "http://localhost:3000")
os.environ.setdefault(
    "TEST_DATABASE_URL", "postgresql+asyncpg://demux:demux@localhost:5432/demux_test"
)
os.environ["ENV"] = "test"
os.environ.setdefault("SECRET_KEY", "test-secret-key-not-for-production")
# Fixed test keys, whatever the local .env says.
os.environ["DATA_ENCRYPTION_KEY"] = "dGVzdC1kYXRhLWtleS0zMi1ieXRlcy0tLS0tLS0tLS0="
os.environ["DATA_ENCRYPTION_OLD_KEYS"] = ""
os.environ["TOKEN_ENCRYPTION_KEY"] = "kPzK0H3cT0f3sX3r3l0mJQ0wqk0sYc5m2b3Zt1Vq3eE="
os.environ["BETTER_AUTH_SECRET"] = "test-better-auth-secret"
os.environ.setdefault("GOOGLE_CLIENT_ID", "test-client")
os.environ.setdefault("GOOGLE_CLIENT_SECRET", "test-secret")
# Outlook off unless a test turns it on, whatever the local .env says.
os.environ["MICROSOFT_CLIENT_ID"] = ""
os.environ["MICROSOFT_CLIENT_SECRET"] = ""
os.environ["MICROSOFT_TENANT"] = "common"
os.environ["BACKEND_URL"] = "http://localhost:8000"
os.environ["AGENT_DEBUG_TRANSCRIPTS"] = "false"
os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]

from collections.abc import AsyncIterator  # noqa: E402

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy import select, text  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine  # noqa: E402

from app.api.deps import get_current_user  # noqa: E402
from app.db.base import Base  # noqa: E402
from app.db.session import get_session  # noqa: E402
from app.main import app  # noqa: E402
from app.models import AccessGrant, User  # noqa: E402
from tests.helpers import add_mailbox  # noqa: E402

TEST_EMAILS = ("dev@demux.local", "other@demux.local")


@pytest.fixture(autouse=True)
def _no_setup_wait(monkeypatch):
    """Builds in tests use the recommended setup answers at once unless a test waits."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "SETUP_WAIT_SECONDS", 0)


@pytest_asyncio.fixture(scope="session")
async def engine():
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    async with engine.begin() as conn:
        # The whole schema, not `drop_all`: tables or constraints that the models no
        # longer have (after a migration) would otherwise block dropping the others.
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def session(engine) -> AsyncIterator[AsyncSession]:
    async with engine.connect() as conn:
        outer = await conn.begin()
        async with AsyncSession(
            bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False
        ) as s:
            yield s
        await outer.rollback()


@pytest_asyncio.fixture(autouse=True)
async def _test_users_have_access(session):
    session.add_all([AccessGrant(email=e, note="tests") for e in TEST_EMAILS])
    await session.flush()


@pytest_asyncio.fixture
async def no_access(session):
    """The test users lose their free access: they are signed in but have not paid."""
    from sqlalchemy import delete

    await session.execute(delete(AccessGrant).where(AccessGrant.email.in_(TEST_EMAILS)))
    await session.flush()


@pytest.fixture(autouse=True)
def _override_session(session):
    async def _get_session():
        yield session
        await session.commit()

    app.dependency_overrides[get_session] = _get_session
    yield
    app.dependency_overrides.clear()


async def _make_user(session: AsyncSession, email: str) -> User:
    """A verified test user with a Gmail connected to their account."""
    user = await session.scalar(select(User).where(User.email == email))
    if user is None:
        user = User(email=email, email_verified=True)
        session.add(user)
        await session.flush()
        await add_mailbox(session, user.id, email=email)
    return user


@pytest_asyncio.fixture
async def client(session) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest_asyncio.fixture
async def other_client(session) -> AsyncIterator[AsyncClient]:
    """A client acting as a second user; shares the same DB transaction as `client`."""
    other = await _make_user(session, "other@demux.local")

    async def _other_user() -> User:
        return other

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        # Swap the user only for requests made through this client.
        original = c.request

        async def request(*args, **kwargs):
            app.dependency_overrides[get_current_user] = _other_user
            try:
                return await original(*args, **kwargs)
            finally:
                app.dependency_overrides.pop(get_current_user, None)

        c.request = request  # type: ignore[method-assign]
        yield c


class SessionFactory:
    """Mimics async_sessionmaker for code that opens its own sessions (worker, persister):
    every `async with factory()` yields the test's transactional session."""

    def __init__(self, session: AsyncSession):
        import asyncio

        self.session = session
        self.lock = asyncio.Lock()  # one shared session: concurrent phases take turns

    def __call__(self):
        return self

    async def __aenter__(self) -> AsyncSession:
        await self.lock.acquire()
        return self.session

    async def __aexit__(self, *exc) -> None:
        self.lock.release()


@pytest.fixture
def session_factory(session) -> SessionFactory:
    return SessionFactory(session)


@pytest_asyncio.fixture
async def dev_user(session) -> User:
    return await _make_user(session, "dev@demux.local")
