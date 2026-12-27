import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from homelab_api.core.config import get_settings
from homelab_api.core.db import Base

# Import every module's models here so autogenerate can see them.
from homelab_api.modules.audit import models as _audit  # noqa: F401
from homelab_api.modules.auth import models as _auth  # noqa: F401
from homelab_api.modules.events import models as _events  # noqa: F401
from homelab_api.modules.files import models as _files  # noqa: F401
from homelab_api.modules.sharing import models as _sharing  # noqa: F401
from homelab_api.modules.shopping_lists import models as _shopping_lists  # noqa: F401
from homelab_api.modules.users import models as _users  # noqa: F401

config = context.config
config.set_main_option("sqlalchemy.url", get_settings().database_url)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
