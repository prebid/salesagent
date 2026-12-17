"""The operator's migration command needs a real Alembic filesystem, not a buyer wire."""

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

from alembic import command
from scripts.ops.check_migration_heads import create_merge_migration


def test_merge_returns_the_created_revision_id(tmp_path: Path) -> None:
    cfg = Config()
    cfg.config_file_name = str(tmp_path / "alembic.ini")
    command.init(cfg, str(tmp_path / "migrations"))
    first = command.revision(cfg, message="first branch", head="base")
    second = command.revision(cfg, message="second branch", head="base")
    assert first is not None and second is not None

    revision = create_merge_migration(cfg, [first.revision, second.revision])

    assert isinstance(revision, str)
    merged = ScriptDirectory.from_config(cfg).get_revision(revision)
    assert merged is not None
    assert set(merged.down_revision) == {first.revision, second.revision}
    assert ScriptDirectory.from_config(cfg).get_heads() == [revision]
