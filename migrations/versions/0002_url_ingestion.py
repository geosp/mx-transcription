"""URL ingestion: source_url column; source columns nullable until the download lands.

Upload jobs keep filling the source columns at submit; URL jobs learn them when the
`fetch_media` activity records the downloaded media (issue #3). The widening is
forward-compatible: old code never creates rows with null source fields.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-13 15:30:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NULLABLE_NOW = (
    ("source_filename", sa.String(length=255)),
    ("source_size", sa.BigInteger()),
    ("source_sha256", sa.String(length=64)),
    ("source_key", sa.String(length=512)),
)


def upgrade() -> None:
    op.add_column(
        "transcription_jobs", sa.Column("source_url", sa.String(length=2048), nullable=True)
    )
    for name, type_ in _NULLABLE_NOW:
        op.alter_column("transcription_jobs", name, existing_type=type_, nullable=True)


def downgrade() -> None:
    # Old code requires these; refuse to downgrade while URL jobs exist.
    op.alter_column(
        "transcription_jobs",
        "source_key",
        existing_type=sa.String(length=512),
        nullable=False,
    )
    op.alter_column(
        "transcription_jobs",
        "source_sha256",
        existing_type=sa.String(length=64),
        nullable=False,
    )
    op.alter_column(
        "transcription_jobs", "source_size", existing_type=sa.BigInteger(), nullable=False
    )
    op.alter_column(
        "transcription_jobs",
        "source_filename",
        existing_type=sa.String(length=255),
        nullable=False,
    )
    op.drop_column("transcription_jobs", "source_url")
