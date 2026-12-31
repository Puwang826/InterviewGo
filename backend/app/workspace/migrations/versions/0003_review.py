"""保留导入原始解析，按修订记录每次核对。"""

import sqlalchemy as sa
from alembic import op

revision = "0003_review"
down_revision = "0002_imports"


def upgrade() -> None:
    op.add_column(
        "import_batch", sa.Column("skipped", sa.Integer, nullable=False, server_default="0")
    )
    op.create_table(
        "import_review",
        sa.Column("batch_id", sa.String, sa.ForeignKey("import_batch.id"), primary_key=True),
        sa.Column("revision", sa.Integer, primary_key=True),
        sa.Column("request_digest", sa.String, nullable=False),
        sa.Column("changes", sa.JSON, nullable=False),
        sa.Column("created_at", sa.String, nullable=False),
    )
    # 关联已有或修正后，旧表的公司、岗位、链接仍可用于提示可能重复。
    op.add_column("import_resolution", sa.Column("source_keys", sa.JSON(none_as_null=True)))


def downgrade() -> None:
    op.drop_column("import_resolution", "source_keys")
    op.drop_table("import_review")
    op.drop_column("import_batch", "skipped")
