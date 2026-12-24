import inspect
from pathlib import Path

import betdash.db.repository as repository_module
from betdash.db.repository import Repository


def test_repository_exposes_public_connection_context_manager(tmp_path):
    repo = Repository(str(tmp_path / "repo.sqlite"))

    with repo.connection() as conn:
        value = conn.execute("SELECT 1").fetchone()[0]

    assert value == 1


def test_legacy_connect_still_works_as_context_manager(tmp_path):
    repo = Repository(str(tmp_path / "legacy.sqlite"))

    with repo._connect() as conn:
        value = conn.execute("SELECT 1").fetchone()[0]

    assert value == 1


def test_connection_is_decorated_and_private_calls_are_migrated():
    source = inspect.getsource(Repository.connection)
    assert "@contextmanager" in source

    repository_path = Path(repository_module.__file__).resolve()
    root = repository_path.parent.parent
    offenders = [
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if path.resolve() != repository_path and "._connect()" in path.read_text(encoding="utf-8")
    ]
    assert offenders == []


def test_connection_bounds_sqlite_memory(tmp_path):
    repo = Repository(str(tmp_path / "bounded.sqlite"))
    with repo.connection() as connection:
        page_size = int(connection.execute("PRAGMA page_size").fetchone()[0])
        cache_pages = int(connection.execute("PRAGMA cache_size").fetchone()[0])
        mmap_size = int(connection.execute("PRAGMA mmap_size").fetchone()[0])
        temp_store = int(connection.execute("PRAGMA temp_store").fetchone()[0])
    assert cache_pages * page_size == 8 * 1024 * 1024
    assert mmap_size == 0
    assert temp_store == 1  # FILE
