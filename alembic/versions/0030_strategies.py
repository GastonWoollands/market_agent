"""Add strategy_signal and strategy_validation (contracted 2026-12-29).

Revision ID: 0030_strategies
Revises: 0029_instrument_currency
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "0030_strategies"
down_revision: str | None = "0029_instrument_currency"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "strategy_signal",
        sa.Column("strategy", sa.String(32), primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("as_of", sa.Date(), primary_key=True),
        sa.Column(
            "instrument_id",
            sa.Integer(),
            sa.ForeignKey("instrument.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("rules_hash", sa.String(16), nullable=False),
        sa.Column("checks", JSONB(), nullable=False),
    )
    op.create_table(
        "strategy_validation",
        sa.Column("strategy", sa.String(32), primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("sample", sa.String(16), primary_key=True),
        sa.Column("rules", JSONB(), nullable=False),
        sa.Column("report", JSONB(), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "sample IN ('development', 'holdout')", name="ck_strategy_validation_sample"
        ),
    )


def downgrade() -> None:
    op.drop_table("strategy_validation")
    op.drop_table("strategy_signal")
