"""每题保留一项待求证的协作推测。关闭后不从同一组旧材料重新推断。"""

import sqlalchemy as sa
from alembic import op

revision = "0013_prep_hypothesis"
down_revision = "0012_prep_calls"


def upgrade() -> None:
    op.create_table(
        "prep_hypothesis",
        sa.Column("question_id", sa.String, sa.ForeignKey("prep_question.id"), primary_key=True),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("statement", sa.Text),
        sa.Column("fragment_ids", sa.JSON, nullable=False),
        sa.Column("feedback_turn_id", sa.String, sa.ForeignKey("prep_turn.id")),
        sa.Column("feedback_start", sa.Integer),
        sa.Column("feedback_end", sa.Integer),
        sa.Column("confirmed_id", sa.String, sa.ForeignKey("prep_fragment.id")),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("updated_at", sa.String, nullable=False),
        sa.CheckConstraint("status IN ('active', 'withdrawn', 'invalidated', 'confirmed')"),
        sa.CheckConstraint("(status = 'active') = (statement IS NOT NULL)"),
    )


def downgrade() -> None:
    op.drop_table("prep_hypothesis")
