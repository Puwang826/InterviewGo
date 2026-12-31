"""主动记录申请、实际简历版本、获准保留的 JD 与跨入口操作回执。"""

import sqlalchemy as sa
from alembic import op

revision = "0006_pipeline"
down_revision = "0005_excel_export"


def upgrade() -> None:
    # 不从旧表的空白进度推断申请。既有 application 继续承担是否已投的唯一判断。
    op.create_table(
        "application_progress",
        sa.Column("application_id", sa.String, sa.ForeignKey("application.id"), primary_key=True),
        sa.Column("pending", sa.String),
        sa.Column("started_at", sa.String),
        sa.Column("entry_url", sa.String),
        sa.Column("resume_id", sa.String, sa.ForeignKey("material_version.id")),
        sa.CheckConstraint("pending IN ('active', 'draft') OR pending IS NULL"),
        sa.CheckConstraint("pending IS NULL OR resume_id IS NULL"),
    )
    op.create_table(
        "job_description",
        sa.Column("job_id", sa.String, sa.ForeignKey("opportunity.id"), primary_key=True),
        sa.Column("revision", sa.Integer, primary_key=True),
        sa.Column("body", sa.Text, nullable=False),
        sa.Column("source_url", sa.String),
        sa.Column("created_at", sa.String, nullable=False),
    )
    op.create_table(
        "pipeline_receipt",
        sa.Column("operation_id", sa.String, primary_key=True),
        sa.Column("job_id", sa.String, sa.ForeignKey("opportunity.id"), nullable=False),
        sa.Column("request_digest", sa.String, nullable=False),
        sa.Column("source_keys", sa.JSON(none_as_null=True)),
        sa.Column("created_at", sa.String, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("pipeline_receipt")
    op.drop_table("job_description")
    op.drop_table("application_progress")
