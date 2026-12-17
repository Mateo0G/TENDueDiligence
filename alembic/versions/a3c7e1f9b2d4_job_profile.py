"""company profile and active industry modules

Revision ID: a3c7e1f9b2d4
Revises: f6a1b8c4d3e2
Create Date: 2026-12-17 18:00:00.000000

jobs.profile: the company's industry, business model, stage, who regulates
it, and the optional industry modules its own documents switch on, each
with the evidence for the choice (app/profile.py).
"""
from typing import Sequence, Union

from alembic import op

revision: str = 'a3c7e1f9b2d4'
down_revision: Union[str, Sequence[str], None] = 'f6a1b8c4d3e2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE jobs ADD COLUMN profile JSONB")


def downgrade() -> None:
    op.execute("ALTER TABLE jobs DROP COLUMN profile")
