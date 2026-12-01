"""Остаток под нулём поплавка хранится на резервуаре и входит в полную ёмкость."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0013_tank_heel"
down_revision: Union[str, None] = "0012_drop_gas_empty"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "tanks",
        sa.Column("heel_liters", sa.Float(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("tanks", "heel_liters")
