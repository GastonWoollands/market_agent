"""Add metric_quarter: discrete quarters, one row per version, dated by the SEC filing.

Revision ID: 0028_metric_quarter
Revises: 0027_stock_split
Create Date: 2026-12-29
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0028_metric_quarter"
down_revision: str | None = "0027_stock_split"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "metric_quarter",
        sa.Column(
            "instrument_id",
            sa.Integer(),
            sa.ForeignKey("instrument.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("period_end", sa.Date(), primary_key=True),
        sa.Column("filed_at", sa.Date(), primary_key=True),
        sa.Column("revenue", sa.Numeric(20, 2), nullable=False),
        sa.Column("gross_profit", sa.Numeric(20, 2)),
        sa.Column("ebit", sa.Numeric(20, 2)),
        sa.Column("cfo", sa.Numeric(20, 2)),
        sa.Column("capex", sa.Numeric(20, 2)),
        sa.Column("source", sa.String(16), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("metric_quarter")
