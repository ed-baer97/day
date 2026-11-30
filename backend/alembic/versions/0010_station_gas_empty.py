"""Кассир подтверждает, что газа нет: иначе шкала не опускается ниже 1%."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0010_station_gas_empty"
down_revision: Union[str, None] = "0009_dispense_before_receipts"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "stations",
        sa.Column("gas_empty", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("stations", "gas_empty")
