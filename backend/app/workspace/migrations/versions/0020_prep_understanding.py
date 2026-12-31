"""条目理解是有出处的当前视图，旧对话与材料保持原样。"""

import sqlalchemy as sa
from alembic import op

revision = "0020_prep_understanding"
down_revision = "0019_prep_catalog"


def upgrade():
    op.add_column("prep_project", sa.Column("understanding", sa.JSON, nullable=True))


def downgrade():
    op.drop_column("prep_project", "understanding")
