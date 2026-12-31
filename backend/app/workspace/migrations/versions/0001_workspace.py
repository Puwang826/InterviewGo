"""正式岗位、申请、确认回执与原件版本。"""

import sqlalchemy as sa
from alembic import op

revision = "0001_workspace"
down_revision = None


def upgrade() -> None:
    op.create_table(
        "opportunity",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("company", sa.String, nullable=False),
        sa.Column("title", sa.String, nullable=False),
        sa.Column("company_key", sa.String, nullable=False),
        sa.Column("title_key", sa.String, nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("created_at", sa.String, nullable=False),
    )
    # 名称用于查重，不作为唯一标识。同一岗位以后也可以有不同批次的申请。
    op.create_index("ix_opportunity_names", "opportunity", ["company_key", "title_key"])
    op.create_table(
        "application",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("job_id", sa.String, sa.ForeignKey("opportunity.id"), nullable=False),
        sa.Column("submitted", sa.Boolean, nullable=False),
        sa.Column("applied_on", sa.String),
    )
    op.create_index("ix_application_job", "application", ["job_id"])
    op.create_table(
        "submission_receipt",
        sa.Column("operation_id", sa.String, primary_key=True),
        sa.Column("application_id", sa.String, sa.ForeignKey("application.id"), nullable=False),
        sa.Column("request_digest", sa.String, nullable=False),
        sa.Column("result", sa.JSON, nullable=False),
    )
    op.create_table(
        "material_version",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("name_key", sa.String, nullable=False),
        sa.Column("size", sa.Integer, nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("created_at", sa.String, nullable=False),
        sa.UniqueConstraint("kind", "name_key", "version", name="uq_material_version"),
    )


def downgrade() -> None:
    op.drop_table("material_version")
    op.drop_table("submission_receipt")
    op.drop_table("application")
    op.drop_table("opportunity")
