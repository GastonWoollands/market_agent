"""Add instrument.currency for the curated foreign listings (NULL = US listing in dollars).

Revision ID: 0029_instrument_currency
Revises: 0028_metric_quarter
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0029_instrument_currency"
down_revision: str | None = "0028_metric_quarter"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("instrument", sa.Column("currency", sa.String(3)))


def downgrade() -> None:
    op.drop_column("instrument", "currency")
