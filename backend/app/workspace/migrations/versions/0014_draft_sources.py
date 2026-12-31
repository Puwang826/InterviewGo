"""新草稿保留实际送入的本机来源编号。历史记录不倒推来源。"""

import sqlalchemy as sa
from alembic import op

revision = "0014_draft_sources"
down_revision = "0013_prep_hypothesis"


def upgrade() -> None:
    op.add_column("prep_answer", sa.Column("source_ids", sa.JSON))


def downgrade() -> None:
    op.drop_column("prep_answer", "source_ids")
