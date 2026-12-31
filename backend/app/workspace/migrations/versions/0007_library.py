"""独立资料库与付费任务防重。旧文件按需附加分类，不移动或改写原件。"""

import sqlalchemy as sa
from alembic import op

revision = "0007_library"
down_revision = "0006_pipeline"


def upgrade() -> None:
    op.create_table(
        "advice_request",
        sa.Column("request_id", sa.String, primary_key=True),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("created_at", sa.String, nullable=False),
    )
    op.create_table(
        "library_folder",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("name_key", sa.String, nullable=False, unique=True),
    )
    op.create_table(
        "library_entry",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("title", sa.String, nullable=False),
        sa.Column("body", sa.Text, nullable=False),
        sa.Column("url", sa.Text),
        sa.Column("folder_id", sa.String, sa.ForeignKey("library_folder.id")),
        sa.Column("tags", sa.JSON, nullable=False),
        sa.Column("related", sa.JSON, nullable=False),
        sa.Column("job_ids", sa.JSON, nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("updated_at", sa.String, nullable=False),
    )
    op.create_table(
        "library_history",
        sa.Column("entry_id", sa.String, sa.ForeignKey("library_entry.id"), primary_key=True),
        sa.Column("revision", sa.Integer, primary_key=True),
        sa.Column("snapshot", sa.JSON, nullable=False),
    )


def downgrade() -> None:
    for name in ("library_history", "library_entry", "library_folder", "advice_request"):
        op.drop_table(name)
