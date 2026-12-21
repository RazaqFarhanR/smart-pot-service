import sqlite3
from contextlib import closing
from functools import lru_cache

from core.board_registry import load_registry
from core.config import BASE_DIR, settings


class SchemaError(RuntimeError):
    """Database does not match schema.sql."""


def connect_db(*, existing: bool = False) -> sqlite3.Connection:
    path = settings.resolved_database_path
    connection = sqlite3.connect(
        f"{path.as_uri()}?mode=rw" if existing else path,
        timeout=10.0,
        uri=existing,
    )
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _objects(connection: sqlite3.Connection) -> dict[tuple[str, str], str]:
    return {
        (kind, name): " ".join(sql.split())
        for kind, name, sql in connection.execute(
            "SELECT type, name, sql FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_%' AND sql IS NOT NULL"
        )
    }


@lru_cache(maxsize=1)
def _schema_sql() -> str:
    return (BASE_DIR / "schema.sql").read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def _schema_objects() -> dict[tuple[str, str], str]:
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.executescript(_schema_sql())
        return _objects(connection)


def validate_schema(connection: sqlite3.Connection) -> None:
    if _objects(connection) != _schema_objects():
        raise SchemaError("Skema database tidak sesuai dengan schema.sql. Perbarui view/skema atau gunakan file database baru.")
    registry = load_registry()
    boards = set(connection.execute("SELECT board_id, label, architecture FROM boards"))
    expected = {(b.board_id, b.label, b.architecture) for b in registry.boards}
    if boards != expected:
        raise SchemaError("Data tabel boards tidak sesuai dengan board_registry.json.")


def init_db() -> None:
    db_path = settings.resolved_database_path
    db_path.parent.mkdir(parents=True, exist_ok=True)

    with closing(connect_db()) as connection:
        objects = _objects(connection)
        if objects:
            validate_schema(connection)

        connection.execute("PRAGMA journal_mode = WAL;")
        if not objects:
            connection.executescript(_schema_sql())
            with connection:
                connection.executemany(
                    "INSERT INTO boards(board_id, label, architecture) VALUES (?, ?, ?)",
                    [(b.board_id, b.label, b.architecture) for b in load_registry().boards],
                )
        validate_schema(connection)
