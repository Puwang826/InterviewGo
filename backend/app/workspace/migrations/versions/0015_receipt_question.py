"""保留任务预占时确认的题号。旧回执没有明确归属时只展示项目。"""

import sqlalchemy as sa
from alembic import op

revision = "0015_receipt_question"
down_revision = "0014_draft_sources"


def upgrade() -> None:
    op.add_column("prep_receipt", sa.Column("question_id", sa.String))


def downgrade() -> None:
    op.drop_column("prep_receipt", "question_id")
