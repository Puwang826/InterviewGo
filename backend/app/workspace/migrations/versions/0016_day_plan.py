"""按本机日保存本人采纳的计划。查看建议不会创建记录。"""

import sqlalchemy as sa
from alembic import op

revision = "0016_day_plan"
down_revision = "0015_receipt_question"


def upgrade() -> None:
    op.create_table(
        "day_plan",
        sa.Column("day", sa.String, primary_key=True),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("available", sa.Integer),
        sa.Column("tasks", sa.JSON, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("day_plan")
