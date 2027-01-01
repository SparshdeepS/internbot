from alembic import context

from internagent.db.models import Base
from internagent.db.session import get_engine
from internagent.settings import get_settings


def render_item(type_, obj, autogen_context):
    """Render custom column types as the plain types they store, so migrations never import app code."""
    if type_ == "type":
        name = type(obj).__name__
        if name in ("EncryptedText", "EncryptedJSON"):
            return "sa.LargeBinary()"
        if name == "UTCDateTime":
            return "sa.DateTime(timezone=True)"
    return False


if context.is_offline_mode():  # `alembic upgrade --sql`: print the statements instead of running them
    context.configure(dialect_name=get_settings().db_url.split(":")[0].split("+")[0], literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    with get_engine().connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=Base.metadata,
            render_as_batch=connection.dialect.name == "sqlite",
            render_item=render_item,
        )
        with context.begin_transaction():
            context.run_migrations()
