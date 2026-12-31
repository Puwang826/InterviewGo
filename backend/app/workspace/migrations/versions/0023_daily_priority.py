"""保留原授权、队列和用量，增加日常整理优先级及单次追加调用记录。"""

import sqlalchemy as sa
from alembic import op

revision = "0023_daily_priority"
down_revision = "0022_daily_memory"


def upgrade():
    op.add_column(
        "daily_source", sa.Column("priority", sa.String, nullable=False, server_default="normal")
    )
    op.execute("UPDATE daily_source SET priority = 'urgent' WHERE urgent = 1")
    op.add_column(
        "daily_grant",
        sa.Column("reserve_last", sa.Boolean, nullable=False, server_default=sa.false()),
    )
    # NULL 表示旧记录尚未评估，保留原来的归纳行为。
    op.add_column("daily_note", sa.Column("deep_requested", sa.Boolean))
    op.add_column(
        "daily_call", sa.Column("extra", sa.Boolean, nullable=False, server_default=sa.false())
    )
    op.add_column("daily_call", sa.Column("manual_id", sa.String))
    op.create_index("ux_daily_call_manual", "daily_call", ["manual_id"], unique=True)


def downgrade():
    op.drop_index("ux_daily_call_manual", table_name="daily_call")
    op.drop_column("daily_call", "manual_id")
    op.drop_column("daily_call", "extra")
    op.drop_column("daily_note", "deep_requested")
    op.drop_column("daily_grant", "reserve_last")
    op.drop_column("daily_source", "priority")
