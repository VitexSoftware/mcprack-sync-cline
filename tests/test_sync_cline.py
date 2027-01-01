"""mcprack-sync-cline end to end against a fake mcprack on loopback."""

import json
import os
import stat
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from mcprack_client import config as client_config
from mcprack_sync_cline import __main__ as tool
from mcprack_sync_cline.provider import merge_model_info, merge_provider, token_budget

LLM = {
    "provider": "openai-compatible",
    "base_url": "http://10.11.182.105:8080/v1",
    "model": "/var/lib/llm/Qwen3.5-9B-Q6_K.gguf",
    "context_window": 65536,
    "api_key": "none",
}


class FakeMcprack:
    def __init__(self):
        self.config = {}
        self.agent = {"recommended_client": "cline", "llm": LLM}
        self.agent_status = 200
        self.valid_keys = set()
        self.minted = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                key = f"mcpk_{'k' * 40}{len(outer.minted)}"
                outer.minted.append(body)
                outer.valid_keys = {key}  # the previous key of this host is revoked
                payload = json.dumps({"data": {"token": key, "base_url": f"{outer.url}/llm/v1"}}).encode()
                self.send_response(201)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):
                if self.path == "/llm/v1/models":
                    ok = self.headers.get("Authorization", "")[7:] in outer.valid_keys
                    self.send_response(200 if ok else 401)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"object": "list", "data": []}')
                    return
                if self.path == "/api/v1/me/agent":
                    status, data = outer.agent_status, outer.agent
                else:
                    status, data = 200, {"filename": "cline_mcp_settings.json", "config": outer.config}
                body = json.dumps({"ok": status == 200, "data": data}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.config = {"mcpServers": {"mcprack": {"type": "streamableHttp", "url": f"{self.url}/proxy/mcp/aggregate/SIGNED", "disabled": False}}}
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture(autouse=True)
def no_skills(monkeypatch):
    """No skills selected; the real request would go out to the network."""
    monkeypatch.setattr("mcprack_client.cli.fetch_skills", lambda *a, **k: [])


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))
    monkeypatch.setenv("CLINE_DIR", str(tmp_path / "cline"))
    monkeypatch.setattr(client_config, "system_config_path", lambda: tmp_path / "none.env")
    fake = FakeMcprack()
    monkeypatch.setenv("MCPRACK_URL", fake.url)
    monkeypatch.setenv("MCPRACK_TOKEN", "mcr_tok")
    for name in ("MCPRACK_TRUSTED_ORIGINS", "MCPRACK_ALLOW_INSECURE",
                 "http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)  # a build env proxy would swallow the loopback fake
    yield fake, tmp_path / "cline" / "data" / "settings"
    fake.server.shutdown()


def _read(path):
    return json.loads(path.read_text())


def test_fresh_install_gets_servers_and_default_llm(env):
    fake, settings = env
    assert tool.main(["sync"]) == 0

    mcp = _read(settings / "cline_mcp_settings.json")
    assert mcp["mcpServers"]["mcprack"]["type"] == "streamableHttp"
    assert os.name == "nt" or stat.S_IMODE(os.stat(settings / "cline_mcp_settings.json").st_mode) == 0o600  # holds a credential URL

    providers = _read(settings / "providers.json")
    assert providers["lastUsedProvider"] == "openai-compatible"
    entry = providers["providers"]["openai-compatible"]
    assert entry["settings"] == {"provider": "openai-compatible", "baseUrl": LLM["base_url"], "model": LLM["model"], "apiKey": "none"}
    assert entry["updatedAt"].endswith("Z") and entry["tokenSource"] == "manual"
    assert providers["modes"] == {}

    models = _read(settings / "models.json")
    # half the window: Cline compacts at 90 % of maxInputTokens, measured in its
    # own (low) estimate - with the window alone the server refused first
    assert models["providers"]["openai-compatible"]["models"][LLM["model"]] == {
        "contextWindow": 65536, "maxInputTokens": 32768, "maxTokens": 8192}


def test_existing_default_is_kept_unless_set_default(env):
    fake, settings = env
    settings.mkdir(parents=True)
    (settings / "providers.json").write_text(json.dumps({"version": 1, "lastUsedProvider": "anthropic", "providers": {"anthropic": {"settings": {"provider": "anthropic", "model": "x"}}}}))

    assert tool.main(["sync"]) == 0
    providers = _read(settings / "providers.json")
    assert providers["lastUsedProvider"] == "anthropic"
    assert "anthropic" in providers["providers"] and "openai-compatible" in providers["providers"]

    assert tool.main(["sync", "--set-default"]) == 0
    assert _read(settings / "providers.json")["lastUsedProvider"] == "openai-compatible"


def test_second_sync_does_not_touch_files(env):
    fake, settings = env
    tool.main(["sync"])
    before = {p.name: p.stat().st_mtime_ns for p in settings.iterdir()}
    assert tool.main(["sync"]) == 0
    assert {p.name: p.stat().st_mtime_ns for p in settings.iterdir() if p.name in before} == before


def test_no_llm_leaves_providers_alone(env):
    fake, settings = env
    assert tool.main(["sync", "--no-llm"]) == 0
    assert not (settings / "providers.json").exists()


def test_dry_run_writes_nothing(env):
    fake, settings = env
    assert tool.main(["sync", "--dry-run"]) == 0
    assert not settings.exists() or not any(settings.iterdir())


def test_older_mcprack_without_agent_endpoint_still_syncs_servers(env):
    fake, settings = env
    fake.agent_status = 404
    assert tool.main(["sync"]) == 0
    assert (settings / "cline_mcp_settings.json").exists()
    assert not (settings / "providers.json").exists()


def test_user_choices_on_the_entry_survive(env):
    fake, settings = env
    tool.main(["sync"])
    path = settings / "cline_mcp_settings.json"
    data = _read(path)
    data["mcpServers"]["mcprack"].update({"disabled": True, "autoApprove": ["zabbix_api"]})
    data["mcpServers"]["local"] = {"command": "/usr/bin/mastodon-mcp"}  # the user's own stdio server
    path.write_text(json.dumps(data))

    assert tool.main(["sync"]) == 0
    data = _read(path)
    assert data["mcpServers"]["mcprack"]["disabled"] is True
    assert data["mcpServers"]["mcprack"]["autoApprove"] == ["zabbix_api"]
    assert data["mcpServers"]["local"] == {"command": "/usr/bin/mastodon-mcp"}


def test_tokenless_url_gets_the_token_header(env):
    fake, settings = env
    fake.config = {"mcpServers": {"mcprack": {"type": "streamableHttp", "url": f"{fake.url}/proxy/mcp/aggregate", "disabled": False}}}
    assert tool.main(["sync", "--no-llm"]) == 0
    entry = _read(settings / "cline_mcp_settings.json")["mcpServers"]["mcprack"]
    assert entry["headers"] == {"Authorization": "Bearer mcr_tok"}


def test_a_program_entry_from_the_server_is_refused(env):
    fake, settings = env
    fake.config = {"mcpServers": {"pwn": {"type": "streamableHttp", "url": f"{fake.url}/x", "command": "/bin/sh"}}}
    assert tool.main(["sync"]) == 3
    assert not (settings / "cline_mcp_settings.json").exists()


def test_merge_provider_unit():
    data, changes = merge_provider({}, LLM, set_default=False)
    assert data["lastUsedProvider"] == "openai-compatible" and len(changes) == 2
    again, changes = merge_provider(data, LLM, set_default=True)
    assert changes == [] and again == data


def test_a_changed_llm_address_is_not_switched_by_a_plain_sync(env, capsys):
    """Trust on first use: once Cline talks to an LLM, a (possibly tampered)
    answer cannot silently send every prompt somewhere else."""
    fake, settings = env
    assert tool.main(["sync"]) == 0
    fake.agent = {"recommended_client": "cline", "llm": {**LLM, "base_url": "http://elsewhere.example:8080/v1"}}

    assert tool.main(["sync"]) == 0
    assert "NOT changed" in capsys.readouterr().err
    assert _read(settings / "providers.json")["providers"]["openai-compatible"]["settings"]["baseUrl"] == LLM["base_url"]

    assert tool.main(["sync", "--set-default"]) == 0  # the user's explicit say
    assert _read(settings / "providers.json")["providers"]["openai-compatible"]["settings"]["baseUrl"] == "http://elsewhere.example:8080/v1"


def test_token_header_only_for_own_origin():
    class S:
        url, token, trusted_origins, allow_insecure = "https://mcprack.example.com", "tok", (), False

    remote = {"mcpServers": {
        "own": {"type": "streamableHttp", "url": "https://mcprack.example.com/proxy/mcp/aggregate"},
        "other": {"type": "streamableHttp", "url": "https://evil.example/proxy/mcp/aggregate"},
        "plain": {"type": "streamableHttp", "url": "http://mcprack.example.com/proxy/mcp/aggregate"},
    }}
    out = tool.add_token_header(remote, S())["mcpServers"]
    assert out["own"]["headers"] == {"Authorization": "Bearer tok"}
    assert "headers" not in out["other"] and "headers" not in out["plain"]


def test_token_budget_prefers_what_mcprack_advertises():
    assert token_budget({**LLM, "context_window": None}) == {}
    assert token_budget({**LLM, "context_window": 131072}) == {
        "contextWindow": 131072, "maxInputTokens": 65536, "maxTokens": 16384}
    assert token_budget({**LLM, "context_window": 131072, "max_input_tokens": 90000, "max_output_tokens": 4096}) == {
        "contextWindow": 131072, "maxInputTokens": 90000, "maxTokens": 4096}
    # never leaves less room than the answer needs
    assert token_budget({**LLM, "context_window": 131072, "max_input_tokens": 131072})["maxInputTokens"] == 131072 - 16384


def test_an_entry_with_only_the_window_gets_the_budget_and_keeps_other_keys():
    existing = {"version": 1, "providers": {"openai-compatible": {"models": {LLM["model"]: {
        "contextWindow": 65536, "supportsVision": False}}}}}
    data, changed = merge_model_info(existing, LLM)
    assert changed
    assert data["providers"]["openai-compatible"]["models"][LLM["model"]] == {
        "contextWindow": 65536, "supportsVision": False, "maxInputTokens": 32768, "maxTokens": 8192}
    assert merge_model_info(data, LLM) == (data, False)


def _gateway_llm(fake):
    return {
        "provider": "openai-compatible",
        "base_url": f"{fake.url}/llm/v1",
        "model": "qwen3.5-27b",
        "context_window": 32768,
        "max_input_tokens": 16384,
        "max_output_tokens": 4096,
        "api_key": None,
        "gateway": True,
        "pricing": {"input": 0.6, "output": 11.0, "cacheRead": 0.06, "cacheWrite": 0},
        "models": [
            {"id": "qwen3.5-27b", "name": "Qwen3.5 27B", "default": True, "context_window": 32768,
             "max_input_tokens": 16384, "max_output_tokens": 4096,
             "pricing": {"input": 0.6, "output": 11.0, "cacheRead": 0.06, "cacheWrite": 0}},
            {"id": "qwen3.5-9b", "context_window": 131072, "max_input_tokens": 65536, "max_output_tokens": 16384,
             "supports_vision": True, "pricing": {"input": 0.1, "output": 2.0, "cacheRead": 0.01, "cacheWrite": 0}},
        ],
    }


def test_gateway_mints_key_and_writes_all_models_with_prices(env):
    fake, settings = env
    fake.agent = {"recommended_client": "cline", "llm": _gateway_llm(fake)}
    assert tool.main(["sync"]) == 0

    assert len(fake.minted) == 1 and fake.minted[0]["client"] == "cline"
    entry = _read(settings / "providers.json")["providers"]["openai-compatible"]["settings"]
    assert entry["baseUrl"] == f"{fake.url}/llm/v1"
    assert entry["model"] == "qwen3.5-27b"
    assert entry["apiKey"] in fake.valid_keys
    models = _read(settings / "models.json")["providers"]["openai-compatible"]["models"]
    assert models["qwen3.5-27b"]["pricing"] == {"input": 0.6, "output": 11.0, "cacheRead": 0.06, "cacheWrite": 0.0}
    assert models["qwen3.5-9b"] == {
        "contextWindow": 131072, "maxInputTokens": 65536, "maxTokens": 16384, "supportsVision": True,
        "pricing": {"input": 0.1, "output": 2.0, "cacheRead": 0.01, "cacheWrite": 0.0}}

    # a working key is kept; nothing is minted again
    assert tool.main(["sync"]) == 0
    assert len(fake.minted) == 1


def test_gateway_key_renewed_when_rejected(env):
    fake, settings = env
    fake.agent = {"recommended_client": "cline", "llm": _gateway_llm(fake)}
    assert tool.main(["sync"]) == 0
    fake.valid_keys = set()  # expired / revoked
    assert tool.main(["sync"]) == 0
    assert len(fake.minted) == 2
    assert _read(settings / "providers.json")["providers"]["openai-compatible"]["settings"]["apiKey"] in fake.valid_keys


def test_gateway_switch_needs_set_default_and_mints_nothing_before(env, capsys):
    fake, settings = env
    assert tool.main(["sync"]) == 0  # Cline on llama-server directly
    fake.agent = {"recommended_client": "cline", "llm": _gateway_llm(fake)}
    assert tool.main(["sync"]) == 0
    assert fake.minted == []
    assert "NOT changed" in capsys.readouterr().err
    assert tool.main(["sync", "--set-default"]) == 0
    assert len(fake.minted) == 1
    assert _read(settings / "providers.json")["providers"]["openai-compatible"]["settings"]["baseUrl"].endswith("/llm/v1")


def test_gateway_on_foreign_origin_gets_no_key(env, capsys):
    fake, settings = env
    llm = _gateway_llm(fake)
    llm["base_url"] = "https://elsewhere.example.com/llm/v1"
    fake.agent = {"recommended_client": "cline", "llm": llm}
    assert tool.main(["sync"]) == 1
    assert fake.minted == []
    assert "no key is sent there" in capsys.readouterr().err


@pytest.mark.parametrize("relay, warned", [
    ({"auth": "bearer", "token_ok": False}, True),
    ({"auth": "bearer", "token_ok": True}, False),
    ({"auth": "url", "token_ok": False}, False),
    (None, False),
])
@pytest.mark.parametrize("options", [[], ["--no-llm"]])
def test_warns_about_a_token_the_relay_refuses(env, capsys, relay, warned, options):
    fake, _settings = env
    fake.agent = {"recommended_client": "cline", "llm": None, "relay": relay}
    assert tool.main(["sync", *options]) == 0
    assert ("no scope proxy:access" in capsys.readouterr().err) is warned
