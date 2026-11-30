"""База отпуска до первой приёмки: книга включается, не вычитая старые наливы."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0009_dispense_before_receipts"
down_revision: Union[str, None] = "0008_sensor_watch"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("tanks", sa.Column("dispense_before_receipts", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("tanks", "dispense_before_receipts")
