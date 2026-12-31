"""由工作区启动流程提供连接，与其他模块的迁移记录隔离。"""

from alembic import context

context.configure(
    connection=context.config.attributes["connection"],
    version_table="workspace_alembic_version",
)
with context.begin_transaction():
    context.run_migrations()
