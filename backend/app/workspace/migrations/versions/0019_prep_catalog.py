"""备面目录只组织原项目，对话、原题、个人稿均沿用原主键。"""

import sqlalchemy as sa
from alembic import op

revision = "0019_prep_catalog"
down_revision = "0018_interview_review"


def upgrade():
    op.add_column(
        "prep_project", sa.Column("category", sa.String, nullable=False, server_default="项目")
    )
    op.create_table(
        "prep_category",
        sa.Column("name_key", sa.String, primary_key=True),
        sa.Column("name", sa.String, nullable=False),
    )
    op.execute(
        "INSERT INTO prep_category (name_key, name) SELECT '项目', '项目' WHERE EXISTS (SELECT 1 FROM prep_project)"
    )
    op.create_table(
        "prep_catalog_operation",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("digest", sa.String, nullable=False),
        sa.Column("targets", sa.JSON, nullable=False),
    )


def downgrade():
    op.drop_table("prep_catalog_operation")
    op.drop_table("prep_category")
    op.drop_column("prep_project", "category")
