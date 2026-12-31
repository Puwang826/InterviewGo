"""每次获准的模型调用单独预占，保留用量和引用范围，不保存请求正文。"""

import sqlalchemy as sa
from alembic import op

revision = "0012_prep_calls"
down_revision = "0011_prep_fragments"


def upgrade() -> None:
    op.create_table(
        "prep_call",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("operation_id", sa.String, sa.ForeignKey("prep_receipt.id"), nullable=False),
        sa.Column("task_id", sa.String, nullable=False),
        sa.Column("lookup_request_id", sa.String),
        sa.Column("prior_calls", sa.Integer, nullable=False),
        sa.Column("snapshot_id", sa.String, nullable=False),
        sa.Column("stage", sa.String, nullable=False),
        sa.Column("model_revision", sa.Integer, nullable=False),
        sa.Column("input_digest", sa.String, nullable=False),
        sa.Column("refs", sa.JSON, nullable=False),
        sa.Column("max_tokens", sa.Integer, nullable=False),
        sa.Column("created_at", sa.String, nullable=False),
        sa.Column("received_at", sa.String),
        sa.Column("input_tokens", sa.Integer),
        sa.Column("output_tokens", sa.Integer),
        sa.UniqueConstraint("operation_id", "stage"),
    )


def downgrade() -> None:
    op.drop_table("prep_call")
