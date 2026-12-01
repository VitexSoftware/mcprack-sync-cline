"""Write the LLM mcprack advertises into Cline's provider settings.

The shape is what `cline auth -p <provider> -b <url> -m <model> -k <key>`
writes (cline 3.0.x, verified):

    providers.json
      {"version": 1, "lastUsedProvider": "<provider>", "modes": {},
       "providers": {"<provider>": {"settings": {"provider", "apiKey", "model",
                                                "baseUrl"},
                                    "updatedAt": "<ISO time>",
                                    "tokenSource": "manual"}}}

`updatedAt` matters: Cline prefers the newest provider entry over the one it
remembered in its session database, so it is bumped whenever we change the
entry. The key is written to a file (never put on a command line, where `ps`
would show it), created 0600.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


def _now() -> str:
    """ISO 8601 UTC with milliseconds, like Cline writes it."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class EndpointChange(Exception):
    """mcprack advertises a different LLM address than the one Cline already
    uses for that provider. Every prompt (code, file contents) would go to the
    new address, so a scheduled sync does not switch it on its own."""

    def __init__(self, provider: str, old: str, new: str):
        super().__init__(f"{provider}: {old} -> {new}")
        self.provider, self.old, self.new = provider, old, new


def merge_provider(existing: dict[str, Any], llm: dict[str, Any], *, set_default: bool) -> tuple[dict[str, Any], list[str]]:
    """Return (new providers.json content, list of human-readable changes).
    Other providers and unrelated keys are kept. The advertised provider becomes
    Cline's default when `set_default`, or when Cline has no default yet (a fresh
    install would otherwise start with the Cline cloud account login).

    Trust on first use: an address already configured for the provider is only
    replaced by a different one with `set_default` (the user's explicit say);
    otherwise EndpointChange is raised and nothing is changed."""
    data = dict(existing or {})
    data.setdefault("version", 1)
    data.setdefault("modes", {})
    providers = dict(data.get("providers") or {}) if isinstance(data.get("providers"), dict) else {}
    pid = llm["provider"]
    changes: list[str] = []

    entry = dict(providers.get(pid) or {}) if isinstance(providers.get(pid), dict) else {}
    settings = dict(entry.get("settings") or {}) if isinstance(entry.get("settings"), dict) else {}
    old_url = str(settings.get("baseUrl") or "").strip()
    if old_url and old_url.rstrip("/") != llm["base_url"].rstrip("/") and not set_default:
        raise EndpointChange(pid, old_url, llm["base_url"])
    wanted = {**settings, "provider": pid, "baseUrl": llm["base_url"], "model": llm["model"], "apiKey": llm["api_key"]}
    if wanted != settings:
        changes.append(f"provider {pid}: {llm['model']} @ {llm['base_url']}")

    current_default = data.get("lastUsedProvider")
    make_default = (set_default or not current_default) and current_default != pid
    if make_default:
        changes.append(f"default provider: {current_default or '(none)'} -> {pid}")

    if changes:
        entry.update({"settings": wanted, "updatedAt": _now(), "tokenSource": entry.get("tokenSource") or "manual"})
        providers[pid] = entry
        data["providers"] = providers
        if make_default:
            data["lastUsedProvider"] = pid
    return data, changes


# The same split mcprack's config_formats.llm_token_budget() advertises; used
# when an older mcprack sends only the context window.
INPUT_SHARE = 0.5
MAX_OUTPUT_TOKENS_DEFAULT = 16384


def token_budget(llm: dict[str, Any]) -> dict[str, int]:
    """Cline's models.json fields for the advertised model: `contextWindow` (the
    server's limit), `maxInputTokens` (Cline compacts the conversation at 90 %
    of it) and `maxTokens` (longest answer, reasoning included). Empty when
    mcprack advertises no context window."""
    window = llm.get("context_window")
    if not window:
        return {}
    output = llm.get("max_output_tokens") or min(MAX_OUTPUT_TOKENS_DEFAULT, window // 8)
    output = min(output, window // 2)
    budget = llm.get("max_input_tokens") or int(window * INPUT_SHARE)
    return {"contextWindow": window, "maxInputTokens": max(1, min(budget, window - output)), "maxTokens": output}


def merge_model_info(existing: dict[str, Any], llm: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """models.json: record the context budget of the advertised model, so Cline
    compacts the conversation before the server refuses a request.

    Cline estimates tokens from characters (about 4 per token) while e.g. the
    Qwen tokenizer averages 2-4, so with `contextWindow` alone (= the server
    limit) Cline compacted only after the server had answered "request exceeds
    the available context size". `maxInputTokens` - half the window unless
    mcprack says otherwise - moves the compaction early enough.
    Returns (content, changed)."""
    wanted = token_budget(llm)
    if not wanted:
        return existing, False
    data = dict(existing or {})
    data.setdefault("version", 1)
    providers = dict(data.get("providers") or {}) if isinstance(data.get("providers"), dict) else {}
    provider = dict(providers.get(llm["provider"]) or {})
    models = dict(provider.get("models") or {}) if isinstance(provider.get("models"), dict) else {}
    info = dict(models.get(llm["model"]) or {}) if isinstance(models.get(llm["model"]), dict) else {}
    if all(info.get(key) == value for key, value in wanted.items()):
        return existing, False
    info.update(wanted)
    models[llm["model"]] = info
    provider["models"] = models
    providers[llm["provider"]] = provider
    data["providers"] = providers
    return data, True
