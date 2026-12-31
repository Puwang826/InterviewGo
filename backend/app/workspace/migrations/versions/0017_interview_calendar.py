"""同一应聘下的面试轮次、个人不可用时间和本机操作回执。"""

import sqlalchemy as sa
from alembic import op

revision = "0017_interview_calendar"
down_revision = "0016_day_plan"


def upgrade() -> None:
    op.create_table(
        "interview_round",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("application_id", sa.String, sa.ForeignKey("application.id"), nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("label", sa.String, nullable=False),
        sa.Column("invitation", sa.Text, nullable=False),
        sa.Column("format", sa.String, nullable=False),
        sa.Column("location", sa.String, nullable=False),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("start", sa.String),
        sa.Column("end", sa.String),
        sa.Column("holds", sa.JSON, nullable=False),
        sa.Column("history", sa.JSON, nullable=False),
        sa.Column("result", sa.String, nullable=False),
        sa.Column("follow_up", sa.String, nullable=False),
        sa.Column("created_at", sa.String, nullable=False),
        sa.Column("updated_at", sa.String, nullable=False),
        sa.CheckConstraint("status IN ('invited','confirmed','finished','cancelled')"),
        sa.CheckConstraint("status != 'confirmed' OR start IS NOT NULL"),
        sa.CheckConstraint("status IN ('confirmed','finished') OR start IS NULL"),
        sa.CheckConstraint("end IS NULL OR (start IS NOT NULL AND start < end)"),
    )
    op.create_index("ix_interview_application", "interview_round", ["application_id"])
    op.create_table(
        "interview_busy",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("start", sa.String, nullable=False),
        sa.Column("end", sa.String, nullable=False),
        sa.CheckConstraint("start < end"),
    )
    # 解除标忙后，原操作重放也不能重新占用。回执只留摘要和对象编号。
    op.create_table(
        "interview_receipt",
        sa.Column("operation_id", sa.String, primary_key=True),
        sa.Column("request_digest", sa.String, nullable=False),
        sa.Column("target_id", sa.String, nullable=False),
        sa.Column("created_at", sa.String, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("interview_receipt")
    op.drop_table("interview_busy")
    op.drop_table("interview_round")
