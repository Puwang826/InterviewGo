"""Excel 原件、工作表核对进度和导入回执。"""

import json
import unicodedata

import sqlalchemy as sa
from alembic import op

revision = "0002_imports"
down_revision = "0001_workspace"


def _old_titles(aliases: sa.Table) -> None:
    # D1 更名时不单独记录曾用名。只取可核对到原岗位的有效历史回执。
    rows = op.get_bind().exec_driver_sql(
        "SELECT o.id, o.title_key, CAST(r.result AS BLOB) "
        "FROM submission_receipt r JOIN application a ON a.id = r.application_id "
        "JOIN opportunity o ON o.id = a.job_id"
    )
    found = set()
    for job_id, current, raw in rows:
        try:
            data = json.loads(raw)
        except (ValueError, TypeError, RecursionError):
            continue
        if not isinstance(data, dict) or data.get("id") != job_id:
            continue
        title = data.get("title")
        if not isinstance(title, str) or len(title) > 120 or not title.isprintable():
            continue
        key = " ".join(unicodedata.normalize("NFKC", title).casefold().split())
        if key and key != current:
            found.add((job_id, key))
    if found:
        op.bulk_insert(aliases, [{"job_id": job, "title_key": key} for job, key in found])


def upgrade() -> None:
    op.add_column("opportunity", sa.Column("url", sa.String))
    op.add_column(
        "opportunity", sa.Column("planned", sa.Boolean, nullable=False, server_default=sa.false())
    )
    # 更名前的名称也参与导入查重，但不作为岗位唯一标识。
    aliases = op.create_table(
        "opportunity_alias",
        sa.Column("job_id", sa.String, sa.ForeignKey("opportunity.id"), primary_key=True),
        sa.Column("title_key", sa.String, primary_key=True),
    )
    _old_titles(aliases)
    op.create_table(
        "lead",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("company", sa.String, nullable=False),
        sa.Column("url", sa.String),
        sa.Column("created_at", sa.String, nullable=False),
    )
    op.create_table(
        "import_source",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("digest", sa.String, nullable=False, unique=True),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("sheets", sa.JSON, nullable=False),
    )
    op.create_table(
        "import_batch",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("source_id", sa.String, sa.ForeignKey("import_source.id"), nullable=False),
        sa.Column("sheet", sa.String),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("parser_version", sa.Integer, nullable=False),
        # 预览保留表头、映射、原始状态和来源行号，已处理结果另存。
        sa.Column("preview", sa.JSON),
        sa.Column("total", sa.Integer, nullable=False),
        sa.Column("updated_at", sa.String, nullable=False),
        sa.UniqueConstraint("source_id", "sheet", name="uq_source_sheet"),
    )
    op.create_table(
        "import_resolution",
        sa.Column("batch_id", sa.String, sa.ForeignKey("import_batch.id"), primary_key=True),
        sa.Column("number", sa.Integer, primary_key=True),
        sa.Column("job_id", sa.String, sa.ForeignKey("opportunity.id")),
        sa.Column("application_id", sa.String, sa.ForeignKey("application.id")),
        sa.Column("lead_id", sa.String, sa.ForeignKey("lead.id")),
        sa.CheckConstraint(
            "(job_id IS NOT NULL AND lead_id IS NULL) OR "
            "(job_id IS NULL AND application_id IS NULL AND lead_id IS NOT NULL)",
            name="job_or_lead",
        ),
    )
    op.create_table(
        "import_receipt",
        sa.Column("batch_id", sa.String, sa.ForeignKey("import_batch.id"), primary_key=True),
        sa.Column("revision", sa.Integer, primary_key=True),
        sa.Column("numbers", sa.JSON, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("import_receipt")
    op.drop_table("import_resolution")
    op.drop_table("import_batch")
    op.drop_table("import_source")
    op.drop_table("lead")
    op.drop_table("opportunity_alias")
    op.drop_column("opportunity", "planned")
    op.drop_column("opportunity", "url")
