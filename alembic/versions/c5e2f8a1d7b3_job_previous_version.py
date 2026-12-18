"""previous version of a job's report, for update mode

Revision ID: c5e2f8a1d7b3
Revises: a3c7e1f9b2d4
Create Date: 2026-12-18 12:00:00.000000

jobs.previous_version: the drafted sections as they were when documents
arrived after the report was drafted, plus when that was and which files
are new (app/update_mode.py). Set by a Stage 2 restart; NULL when the job
is not an update.
"""
from typing import Sequence, Union

from alembic import op

revision: str = 'c5e2f8a1d7b3'
down_revision: Union[str, Sequence[str], None] = 'a3c7e1f9b2d4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE jobs ADD COLUMN previous_version JSONB")


def downgrade() -> None:
    op.execute("ALTER TABLE jobs DROP COLUMN previous_version")
