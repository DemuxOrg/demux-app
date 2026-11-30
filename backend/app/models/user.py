"""`users` table.

One row per person using Demux:

- **Login** (written by better-auth in the frontend): `email`, `name`, `first_name`,
  `last_name` (asked at sign-up, editable on the profile page), `email_verified`,
  `image`. The password hash is in `auth_accounts`, sessions in `auth_sessions`.
  One account per email: better-auth stores it lowercased, and `uq_users_email_lower`
  refuses a second row whatever its case.
- **Admin** (`is_admin`): may open /admin. ADMIN_EMAILS in the environment also grants it.

The inboxes Demux reads are not here: the user's Gmail and/or Outlook connections are
in `mail_connections` (app/models/connection.py).
"""

from sqlalchemy import Boolean, Index, Text, false, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, IdMixin, TimestampMixin


class User(IdMixin, TimestampMixin, Base):
    __tablename__ = "users"
    __table_args__ = (Index("uq_users_email_lower", text("lower(email)"), unique=True),)

    # Login (better-auth)
    email: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    first_name: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    last_name: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    email_verified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    image: Mapped[str | None] = mapped_column(Text, nullable=True)

    is_admin: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
