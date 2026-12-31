"""给浏览器上的原件备份分配稳定的工作区标识，不在前端暴露本机路径。"""

from uuid import uuid4

import sqlalchemy as sa
from alembic import op

revision = "0008_library_scope"
down_revision = "0007_library"


def upgrade() -> None:
    scope = op.create_table("library_scope", sa.Column("id", sa.String(32), primary_key=True))
    op.bulk_insert(scope, [{"id": uuid4().hex}])


def downgrade() -> None:
    op.drop_table("library_scope")
