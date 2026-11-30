"""Время последнего принятого замера уровня: следующий — не раньше чем через 5 минут."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0011_level_logged_at"
down_revision: Union[str, None] = "0010_station_gas_empty"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("tanks", sa.Column("level_logged_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("tanks", "level_logged_at")
