from app.core import config


def test_default_runtime_config(monkeypatch):
    for key in (
        "NODE_ROLE",
        "RELAY_GPIO_PIN",
        "PA_API_KEY",
        "NODE_TOKEN",
        "MASTER_WS_URL",
        "NODE_ID",
        "NODE_NAME",
        "CHILD_CACHE_MAX_MB",
        "ADMIN_USERNAME",
        "ADMIN_PASSWORD",
        "ADMIN_PASSWORD_HASH",
        "SESSION_SECRET",
    ):
        monkeypatch.delenv(key, raising=False)
    cfg = config.load_runtime_config(env_path=None)
    assert cfg["node_role"] == "standalone"
    assert cfg["gpio_pin_name"] == "PA20"
    assert cfg["gpio_physical_pin"] == 37
    assert cfg["gpio_line_offset"] == 20
    assert cfg["child_cache_max_mb"] == 500
    assert cfg["admin_username"] == "admin"
    assert cfg["pa_api_key"] == ""
    assert cfg["node_token"] == ""


def test_default_and_env_overrides(monkeypatch):
    monkeypatch.setenv("NODE_ROLE", "child")
    monkeypatch.setenv("RELAY_GPIO_PIN", "PA6")
    monkeypatch.setenv("PA_API_KEY", "secret-api-key")
    monkeypatch.setenv("NODE_TOKEN", "secret-node-token")
    monkeypatch.setenv("MASTER_WS_URL", "ws://100.64.0.1:8000/ws/node/zone-1")
    monkeypatch.setenv("NODE_ID", "zone-1")
    monkeypatch.setenv("NODE_NAME", "Building 1")
    monkeypatch.setenv("CHILD_CACHE_MAX_MB", "250")
    monkeypatch.setenv("ADMIN_USERNAME", "director")
    monkeypatch.setenv("ADMIN_PASSWORD", "Secret123!")
    monkeypatch.setenv("SESSION_SECRET", "sess-sec")
    cfg = config.load_runtime_config(env_path=None)
    assert cfg["node_role"] == "child"
    assert cfg["gpio_pin_name"] == "PA6"
    assert cfg["gpio_physical_pin"] == 7
    assert cfg["gpio_line_offset"] == 6
    assert cfg["pa_api_key"] == "secret-api-key"
    assert cfg["node_token"] == "secret-node-token"
    assert cfg["master_ws_url"] == "ws://100.64.0.1:8000/ws/node/zone-1"
    assert cfg["node_id"] == "zone-1"
    assert cfg["node_name"] == "Building 1"
    assert cfg["child_cache_max_mb"] == 250
    assert cfg["admin_username"] == "director"
    assert cfg["admin_password"] == "Secret123!"
    assert cfg["session_secret"] == "sess-sec"


def test_dotenv_loader_and_invalid_fallbacks(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        'NODE_ROLE=master\nRELAY_GPIO_PIN="PA18"\nPA_API_KEY=\'from-dotenv\'\nCHILD_CACHE_MAX_MB=bad\n',
        encoding="utf-8",
    )
    for key in ("NODE_ROLE", "RELAY_GPIO_PIN", "PA_API_KEY", "CHILD_CACHE_MAX_MB"):
        monkeypatch.delenv(key, raising=False)
    cfg = config.load_runtime_config(env_path=env_file)
    assert cfg["node_role"] == "master"
    assert cfg["gpio_pin_name"] == "PA18"
    assert cfg["gpio_physical_pin"] == 28
    assert cfg["pa_api_key"] == "from-dotenv"
    assert cfg["child_cache_max_mb"] == 500


def test_dotenv_cache_avoids_reread_until_modified(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("PA_API_KEY=v1\n", encoding="utf-8")
    monkeypatch.delenv("PA_API_KEY", raising=False)

    orig_read_text = type(env_file).read_text
    read_count = 0

    def _counting_read_text(self, *args, **kwargs):
        nonlocal read_count
        if self.resolve() == env_file.resolve():
            read_count += 1
        return orig_read_text(self, *args, **kwargs)

    monkeypatch.setattr(type(env_file), "read_text", _counting_read_text)

    cfg1 = config.load_runtime_config(env_path=env_file)
    cfg2 = config.load_runtime_config(env_path=env_file)
    assert cfg1["pa_api_key"] == "v1"
    assert cfg2["pa_api_key"] == "v1"
    assert read_count == 1

    env_file.write_text("PA_API_KEY=v2_updated\n", encoding="utf-8")
    cfg3 = config.load_runtime_config(env_path=env_file)
    assert cfg3["pa_api_key"] == "v2_updated"
    assert read_count == 2
