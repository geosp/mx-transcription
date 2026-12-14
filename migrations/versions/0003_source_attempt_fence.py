"""URL ingestion: source_attempt fence column.

A heartbeat- or start-to-close-timeout can leave an old `fetch_media` attempt alive
(a "zombie") while a higher-numbered retry runs. Recording which attempt committed the
source lets the commit be a single-writer operation: an attempt records the source only
while no higher attempt has claimed it, so a late zombie can never overwrite a committed
source's bytes or provenance.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-14 11:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "transcription_jobs",
        sa.Column("source_attempt", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("transcription_jobs", "source_attempt")
