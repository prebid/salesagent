"""Per-worker origin files share the harness's registration and cleanup contract."""

import pytest


@pytest.mark.parametrize("host", ["base", "create", "sync", "delivery", "publisher"])
def test_origin_registration_is_cached_and_released_for_each_host(host, tmp_path, monkeypatch):
    from tests.harness import _base
    from tests.harness.creative_sync import CreativeSyncEnv
    from tests.harness.delivery_poll import DeliveryPollEnv
    from tests.harness.media_buy_create import MediaBuyCreateEnv
    from tests.harness.publisher_authorization import PublisherAuthorizationEnv
    from tests.harness.transport import E2EConfig

    monkeypatch.setattr(_base, "PUBLISHER_FILES_DIR", tmp_path)
    env_type = {
        "base": _base.BaseTestEnv,
        "create": MediaBuyCreateEnv,
        "sync": CreativeSyncEnv,
        "delivery": DeliveryPollEnv,
        "publisher": PublisherAuthorizationEnv,
    }[host]
    env = env_type(
        e2e_config=E2EConfig(base_url="http://unused", postgres_url="postgresql://unused/db", server_host="127.0.0.1")
    )
    errors = []
    try:
        files = env._registered_server_files()
        assert files == tmp_path / "127.0.0.1"
        assert files.is_dir()
        (files / "bundle.zip").write_bytes(b"served bytes")
        assert env._registered_server_files() is files
        assert len([label for label, _ in env._enter_cleanups if label.startswith("publisher_origin:")]) == 1
    finally:
        env._release_entered(errors)
    assert errors == []
    assert not files.exists()
