"""Шкала больше не держится на 1 %: флаг «газа нет» не нужен."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0012_drop_gas_empty"
down_revision: Union[str, None] = "0011_level_logged_at"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_column("stations", "gas_empty")


def downgrade() -> None:
    op.add_column(
        "stations",
        sa.Column("gas_empty", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
