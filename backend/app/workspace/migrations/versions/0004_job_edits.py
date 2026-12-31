"""保存每次手工修订前的正式投递，用于溯源和识别旧清单。"""

import sqlalchemy as sa
from alembic import op

revision = "0004_job_edits"
down_revision = "0003_review"


def upgrade() -> None:
    op.create_table(
        "job_edit",
        sa.Column("job_id", sa.String, sa.ForeignKey("opportunity.id"), primary_key=True),
        sa.Column("revision", sa.Integer, primary_key=True),
        sa.Column("company", sa.String, nullable=False),
        sa.Column("title", sa.String, nullable=False),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("applied_on", sa.String),
        sa.Column("url", sa.String),
        sa.Column("created_at", sa.String, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("job_edit")
