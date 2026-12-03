"""Уровнемер стоит ниже нуля шкалы: отдельный остаток под поплавком не ведём."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0014_drop_tank_heel"
down_revision: Union[str, None] = "0013_tank_heel"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_column("tanks", "heel_liters")


def downgrade() -> None:
    op.add_column(
        "tanks",
        sa.Column("heel_liters", sa.Float(), nullable=False, server_default="0"),
    )
