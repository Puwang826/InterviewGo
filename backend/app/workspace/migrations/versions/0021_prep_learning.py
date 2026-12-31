"""单题增量整理进度和直接依赖原话的归纳。旧记录不补猜进度。"""

import sqlalchemy as sa
from alembic import op

revision = "0021_prep_learning"
down_revision = "0020_prep_understanding"


def upgrade():
    op.create_table(
        "prep_learning",
        sa.Column("operation_id", sa.String, sa.ForeignKey("prep_receipt.id"), primary_key=True),
        sa.Column("question_id", sa.String, sa.ForeignKey("prep_question.id"), nullable=False),
        sa.Column("cursor", sa.Integer),
        sa.Column("last_ordinal", sa.Integer),
        sa.Column("reflected", sa.JSON, nullable=False),
        sa.Column("adopted", sa.JSON, nullable=False),
    )
    op.create_index("ix_prep_learning_question", "prep_learning", ["question_id"])
    op.create_table(
        "prep_insight",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("revision", sa.Integer, primary_key=True),
        sa.Column("question_id", sa.String, sa.ForeignKey("prep_question.id"), nullable=False),
        sa.Column("operation_id", sa.String, sa.ForeignKey("prep_receipt.id"), nullable=False),
        sa.Column("level", sa.String, nullable=False),
        sa.Column("text", sa.String),
        sa.Column("fragment_ids", sa.JSON, nullable=False),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("created_at", sa.String, nullable=False),
        sa.CheckConstraint("revision > 0 AND level IN ('topic','pattern','profile')"),
        sa.CheckConstraint(
            "status IN ('active','revised','withdrawn','disabled','deleted','invalid')"
        ),
    )
    op.create_index("ix_prep_insight_question", "prep_insight", ["question_id", "status"])


def downgrade():
    op.drop_table("prep_insight")
    op.drop_table("prep_learning")
