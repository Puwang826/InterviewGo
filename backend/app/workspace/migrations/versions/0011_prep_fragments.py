"""按原发言的字符区间保存片段、失效与采用。保留旧手写经验和历史回复。"""

import sqlalchemy as sa
from alembic import op

revision = "0011_prep_fragments"
down_revision = "0010_prep_dependencies"


def upgrade() -> None:
    # 原话只保存在 prep_turn。旧概括无法证明字符区间，不进行推断或回填。
    op.create_table(
        "prep_fragment",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("turn_id", sa.String, sa.ForeignKey("prep_turn.id"), nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("source_digest", sa.String, nullable=False),
        sa.Column("start", sa.Integer, nullable=False),
        sa.Column("end", sa.Integer, nullable=False),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("created_at", sa.String, nullable=False),
        sa.UniqueConstraint("turn_id", "revision", "start", "end"),
        sa.CheckConstraint('revision > 0 AND start >= 0 AND "end" > start'),
    )
    op.create_table(
        "prep_fragment_change",
        sa.Column("target_id", sa.String, sa.ForeignKey("prep_fragment.id"), primary_key=True),
        sa.Column("action", sa.String, primary_key=True),
        sa.Column("replacement_id", sa.String, sa.ForeignKey("prep_fragment.id")),
        sa.Column("evidence_turn_id", sa.String, sa.ForeignKey("prep_turn.id")),
        sa.Column("evidence_revision", sa.Integer),
        sa.Column("evidence_start", sa.Integer),
        sa.Column("evidence_end", sa.Integer),
        sa.Column("created_at", sa.String, nullable=False),
        sa.CheckConstraint("action IN ('correct', 'resolve', 'disable', 'delete')"),
        sa.CheckConstraint("(action = 'correct') = (replacement_id IS NOT NULL)"),
    )
    # 每条 M1 回复都有一行。空数组表示明确的零项，缺少记录不作此解释。
    op.create_table(
        "prep_fragment_usage",
        sa.Column("assistant_turn_id", sa.String, sa.ForeignKey("prep_turn.id"), primary_key=True),
        sa.Column("sent_ids", sa.JSON, nullable=False),
        sa.Column("adopted", sa.JSON, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("prep_fragment_usage")
    op.drop_table("prep_fragment_change")
    op.drop_table("prep_fragment")
