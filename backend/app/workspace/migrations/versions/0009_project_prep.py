"""项目备面。用项目修订串行化更改，用题目 ID 隔离原讨论与个人稿。"""

import sqlalchemy as sa
from alembic import op

revision = "0009_project_prep"
down_revision = "0008_library_scope"


def key():
    return sa.Column("id", sa.String, primary_key=True)


def project():
    return sa.Column("project_id", sa.String, sa.ForeignKey("prep_project.id"), nullable=False)


def question(*, nullable=False):
    return sa.Column("question_id", sa.String, sa.ForeignKey("prep_question.id"), nullable=nullable)


def created():
    return sa.Column("created_at", sa.String, nullable=False)


def upgrade() -> None:
    op.create_table(
        "prep_project",
        key(),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("resume_id", sa.String, sa.ForeignKey("material_version.id")),
        sa.Column("resume_label", sa.Text),
        sa.Column("sources", sa.JSON, nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("current_id", sa.String),
        sa.Column("updated_at", sa.String, nullable=False),
        created(),
    )
    op.create_table(
        "prep_question",
        key(),
        project(),
        sa.Column("topic", sa.Text, nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("depth", sa.String),
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column("criteria", sa.Text, nullable=False),
        sa.Column("evidence", sa.JSON, nullable=False),
        sa.Column("ordinal", sa.Integer, nullable=False),
        sa.UniqueConstraint("project_id", "ordinal"),
    )
    op.create_table(
        "prep_turn",
        key(),
        project(),
        question(nullable=True),
        sa.Column("role", sa.String, nullable=False),
        sa.Column("style", sa.String, nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("used_memory", sa.String),
        sa.Column("ordinal", sa.Integer, nullable=False),
        sa.UniqueConstraint("project_id", "ordinal"),
        created(),
    )
    op.create_table(
        "prep_memory",
        key(),
        question(),
        sa.Column("turn_id", sa.String, sa.ForeignKey("prep_turn.id"), nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("active", sa.Boolean, nullable=False),
        sa.Column("updated_at", sa.String, nullable=False),
        created(),
    )
    op.create_index("ix_prep_memory_question", "prep_memory", ["question_id"])
    op.create_table(
        "prep_answer",
        key(),
        question(),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("evidence", sa.JSON, nullable=False),
        sa.Column("confirmed", sa.Boolean, nullable=False),
        created(),
    )
    op.create_index("ix_prep_answer_question", "prep_answer", ["question_id", "created_at"])
    op.create_table(
        "prep_receipt",
        key(),
        project(),
        sa.Column("digest", sa.String, nullable=False),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("finished", sa.Boolean, nullable=False),
        created(),
    )


def downgrade() -> None:
    for group in ("receipt", "answer", "memory", "turn", "question", "project"):
        op.drop_table("prep_" + group)
