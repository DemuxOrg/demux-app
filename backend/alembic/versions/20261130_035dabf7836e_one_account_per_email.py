"""one account per email, whatever its case

`users.email` was already unique, and better-auth stores it lowercased. This adds a
unique index on `lower(email)`, so a second account can't exist for the same address
in another case, whatever writes the row.

It stops if such duplicates already exist: merging two accounts is a decision for a
person (find them with
`SELECT lower(email), count(*) FROM users GROUP BY 1 HAVING count(*) > 1`).

Revision ID: 035dabf7836e
Revises: 8a24cccf9b8a
Create Date: 2026-11-30 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "035dabf7836e"
down_revision: str | None = "8a24cccf9b8a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    duplicates = op.get_bind().scalar(
        sa.text(
            "SELECT count(*) FROM (SELECT lower(email) FROM users GROUP BY 1 HAVING count(*) > 1) d"
        )
    )
    if duplicates:
        raise RuntimeError(
            f"{duplicates} email address(es) have more than one account (different case). "
            "Merge or remove them first, then run the migration again."
        )
    op.create_index("uq_users_email_lower", "users", [sa.text("lower(email)")], unique=True)


def downgrade() -> None:
    op.drop_index("uq_users_email_lower", table_name="users")
