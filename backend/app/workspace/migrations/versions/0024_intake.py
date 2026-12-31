"""本人保存的求职概况。未保存的评估只在任务回执中留校验摘要。"""

import sqlalchemy as sa
from alembic import op

revision = "0024_intake"
down_revision = "0023_daily_priority"


def upgrade():
    op.add_column("semantic_task", sa.Column("assessment_digest", sa.String(64)))
    op.create_table(
        "intake_record",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("body", sa.JSON(none_as_null=True)),
        sa.Column("updated_at", sa.String),
    )
    op.execute("INSERT INTO intake_record (id, revision) VALUES (1, 0)")


def downgrade():
    op.drop_table("intake_record")
    op.drop_column("semantic_task", "assessment_digest")
