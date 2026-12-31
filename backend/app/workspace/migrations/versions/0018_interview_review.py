"""每轮的面后文字、讨论与材料索引。音频独立保存，授权回执不含原文。"""

import sqlalchemy as sa
from alembic import op

revision = "0018_interview_review"
down_revision = "0017_interview_calendar"


def upgrade():
    op.create_table(
        "interview_journal",
        sa.Column("round_id", sa.String, sa.ForeignKey("interview_round.id"), primary_key=True),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("segments", sa.JSON, nullable=False),
        sa.Column("activity", sa.JSON, nullable=False),
        sa.Column("fragments", sa.JSON, nullable=False),
    )
    op.create_table(
        "interview_recording",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("round_id", sa.String, sa.ForeignKey("interview_round.id"), nullable=False),
        sa.Column("filename", sa.String, nullable=False),
        sa.Column("media_type", sa.String, nullable=False),
        sa.Column("digest", sa.String, nullable=False),
        sa.Column("size", sa.Integer, nullable=False),
        sa.Column("created_at", sa.String, nullable=False),
        sa.UniqueConstraint("round_id", "digest"),
    )
    op.create_table(
        "semantic_task",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("mode", sa.String, nullable=False),
        sa.Column("scope_digest", sa.String, nullable=False),
        sa.Column("state", sa.String, nullable=False),
        sa.Column("input_tokens", sa.Integer),
        sa.Column("output_tokens", sa.Integer),
        sa.Column("created_at", sa.String, nullable=False),
    )


def downgrade():
    for table in ("semantic_task", "interview_recording", "interview_journal"):
        op.drop_table(table)
