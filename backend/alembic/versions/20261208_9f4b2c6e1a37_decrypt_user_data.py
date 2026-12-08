"""decrypt user data: roll back encryption at rest (20261205)

Migration 5c1e9a7d2b40 moved user data into encrypted `<name>_enc` bytea columns. The
app no longer encrypts, so this one runs that migration's downgrade forward: every value
is decrypted back into its clear column (with the column's old type, default and NOT
NULL), the mail tokens go back to Fernet (TOKEN_ENCRYPTION_KEY), and the clear helper
columns `workspaces.record_count` and `runs.no_new_emails` are dropped. The schema ends
exactly as it was at b4aa52e347f9.

Needs DATA_ENCRYPTION_KEY (the key the data was encrypted with) when there are rows, and
TOKEN_ENCRYPTION_KEY when mail tokens exist. Without them it fails before committing
anything, and the database stays encrypted.

Downgrade encrypts everything again (5c1e9a7d2b40's upgrade).

Revision ID: 9f4b2c6e1a37
Revises: 5c1e9a7d2b40
Create Date: 2026-12-08 20:00:00.000000
"""

import importlib.util
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType

revision: str = "9f4b2c6e1a37"
down_revision: str | None = "5c1e9a7d2b40"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _encrypt_migration() -> ModuleType:
    """Migration 5c1e9a7d2b40, whose downgrade (tested on seeded data) is this upgrade."""
    path = Path(__file__).with_name("20261205_5c1e9a7d2b40_encrypt_user_data.py")
    spec = importlib.util.spec_from_file_location("_demux_encrypt_user_data", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def upgrade() -> None:
    _encrypt_migration().downgrade()


def downgrade() -> None:
    _encrypt_migration().upgrade()
