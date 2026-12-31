"""识别同一工作区原样传回的导出文件，不留工作簿副本或搜索词。"""

import sqlalchemy as sa
from alembic import op

revision = "0005_excel_export"
down_revision = "0004_job_edits"


def upgrade() -> None:
    op.create_table(
        "excel_export",
        sa.Column("digest", sa.String(64), primary_key=True),
        sa.Column("job_count", sa.Integer, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("excel_export")
