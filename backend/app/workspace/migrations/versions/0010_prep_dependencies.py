"""记录助手发言实际带入的来源，旧回复仍可回看。"""

import sqlalchemy as sa
from alembic import op

revision = "0010_prep_dependencies"
down_revision = "0009_project_prep"


def upgrade() -> None:
    op.add_column("prep_turn", sa.Column("source_ids", sa.JSON))
    op.create_index("ix_prep_receipt_project", "prep_receipt", ["project_id"])


def downgrade() -> None:
    op.drop_index("ix_prep_receipt_project", table_name="prep_receipt")
    op.drop_column("prep_turn", "source_ids")
