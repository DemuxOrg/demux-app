"""merge evals and access heads

Revision ID: 6f1bbdc0185e
Revises: 8763a1dca3a2, e6e6d0fa4670
Create Date: 2026-11-28 22:18:17.292494
"""

from collections.abc import Sequence


revision: str = "6f1bbdc0185e"
down_revision: str | tuple[str, ...] | None = ("8763a1dca3a2", "e6e6d0fa4670")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
