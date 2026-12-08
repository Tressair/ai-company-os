from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from .models import Setting
from .totp import LAST_KEY


def consume_counter(db: Session, counter: int) -> bool:
    """Claim a newer counter in the transaction that records the successful sign-in."""
    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else postgres_insert
    statement = insert(Setting).values(key=LAST_KEY, value={"counter": counter})
    statement = statement.on_conflict_do_update(
        index_elements=[Setting.key],
        set_={"value": statement.excluded.value},
        where=func.coalesce(Setting.value["counter"].as_integer(), -1) < counter,
    ).returning(Setting.key)
    return db.execute(statement).scalar_one_or_none() is not None
