"""书桌按任务授权和日常记忆。旧工作区默认不开启，不追溯既往聊天。"""

import sqlalchemy as sa
from alembic import op

revision = "0022_daily_memory"
down_revision = "0021_prep_learning"


def upgrade():
    op.create_table(
        "desk_grant",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("config", sa.JSON, nullable=False),
    )
    op.create_table(
        "desk_step",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("request_id", sa.String, nullable=False),
        sa.Column("step", sa.Integer, nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("usage", sa.JSON),
        sa.Column("created_at", sa.String, nullable=False),
        sa.UniqueConstraint("request_id", "step"),
    )
    op.create_table(
        "daily_grant",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("scope", sa.String, nullable=False),
        sa.Column("enabled", sa.Boolean, nullable=False),
        sa.Column("model_revision", sa.Integer, nullable=False),
        sa.Column("max_calls", sa.Integer, nullable=False),
        sa.Column("message", sa.String, nullable=False),
        sa.CheckConstraint("id = 1 AND max_calls BETWEEN 1 AND 24"),
    )
    op.create_table(
        "daily_call",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("scope", sa.String, nullable=False),
        sa.Column("model_revision", sa.Integer, nullable=False),
        sa.Column("day", sa.String, nullable=False),
        sa.Column("mode", sa.String, nullable=False),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("created_at", sa.String, nullable=False),
        sa.Column("refs", sa.JSON, nullable=False),
        sa.Column("usage", sa.JSON),
        sa.CheckConstraint("status IN ('pending','saved','discarded','unknown')"),
    )
    op.create_index("ix_daily_call_day", "daily_call", ["day"])
    op.create_table(
        "daily_source",
        sa.Column("ordinal", sa.Integer, primary_key=True),
        sa.Column("id", sa.String, nullable=False, unique=True),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("scope", sa.String, nullable=False),
        sa.Column("text", sa.Text),
        sa.Column("at", sa.String, nullable=False),
        sa.Column("pending", sa.Boolean, nullable=False),
        sa.Column("urgent", sa.Boolean, nullable=False),
        sa.Column("operation_id", sa.String, sa.ForeignKey("daily_call.id")),
    )
    op.create_index("ix_daily_queue", "daily_source", ["scope", "pending", "ordinal"])
    op.create_table(
        "daily_note",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("source_id", sa.String, sa.ForeignKey("daily_source.id"), nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("start", sa.Integer, nullable=False),
        sa.Column("end", sa.Integer, nullable=False),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("operation_id", sa.String, sa.ForeignKey("daily_call.id"), nullable=False),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("changed_by", sa.String, sa.ForeignKey("daily_call.id")),
        sa.Column("reflected", sa.Boolean, nullable=False),
        sa.Column("supported", sa.Boolean, nullable=False),
        sa.CheckConstraint("start >= 0 AND end > start"),
        sa.UniqueConstraint("source_id", "revision", "start", "end"),
    )
    op.create_index("ix_daily_change", "daily_note", ["status", "reflected"])
    op.create_table(
        "daily_insight",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("revision", sa.Integer, primary_key=True),
        sa.Column("operation_id", sa.String, sa.ForeignKey("daily_call.id"), nullable=False),
        sa.Column("level", sa.String, nullable=False),
        sa.Column("text", sa.String),
        sa.Column("note_ids", sa.JSON, nullable=False),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("at", sa.String, nullable=False),
    )


def downgrade():
    for name in (
        "daily_insight",
        "daily_note",
        "daily_source",
        "daily_call",
        "daily_grant",
        "desk_step",
        "desk_grant",
    ):
        op.drop_table(name)
