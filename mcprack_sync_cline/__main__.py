"""mcprack-sync-cline: Cline CLI's MCP servers and LLM from mcprack."""

from __future__ import annotations

import argparse
import re
import socket
import sys
from typing import Any
from urllib.parse import urlsplit

from mcprack_client.api import McprackApiError, create_llm_key, fetch_agent, llm_key_works
from mcprack_client.cli import run_cli
from mcprack_client.validate import origin_of, transport_is_acceptable
from mcprack_client.write import ConcurrentModification, atomic_write_json, file_signature, load_json_file

from .paths import mcp_settings_path, models_path, providers_path, skills_dir
from .provider import EndpointChange, merge_model_info, merge_provider, model_entries

# Relay routes that carry no credential of their own (OAuth / Bearer mode).
# Cline does not expand ${VAR}, so for these the token is written as a header.
_TOKENLESS = re.compile(r"/proxy/mcp/(aggregate(/p/\d+)?|\d+)/?$")
# Per-entry keys the user sets in Cline (tool auto-approval, switching a server
# off, a longer timeout): a sync never overrides them.
KEEP_LOCAL = frozenset({"disabled", "autoApprove", "alwaysAllow", "timeout"})


def _extend_sync(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--no-llm",
        action="store_true",
        help="Only sync the MCP servers; leave Cline's LLM provider settings alone",
    )
    parser.add_argument(
        "--set-default",
        action="store_true",
        help="Make the LLM mcprack advertises Cline's default provider (done automatically when Cline "
        "has no default yet); also accepts a changed LLM address, which a plain sync refuses",
    )


def add_token_header(remote: dict[str, Any], settings: Any) -> dict[str, Any]:
    """Give tokenless relay URLs the user's API token as a Bearer header.
    Runs after validation - the header is ours, not the server's text."""
    servers = remote.get("mcpServers")
    if not isinstance(servers, dict):
        return remote
    # Validation already confined every URL to these origins and to TLS; check
    # again right where the token is attached, so it can never go elsewhere.
    own = {origin_of(u) for u in (settings.url, *settings.trusted_origins)} - {None}
    patched = {}
    for name, entry in servers.items():
        url = entry.get("url", "") if isinstance(entry, dict) else ""
        if (
            isinstance(entry, dict)
            and _TOKENLESS.search(urlsplit(url).path)
            and "headers" not in entry
            and origin_of(url) in own
            and transport_is_acceptable(url, allow_insecure=settings.allow_insecure)
        ):
            entry = {**entry, "headers": {"Authorization": f"Bearer {settings.token}"}}
        patched[name] = entry
    return {**remote, "mcpServers": patched}


def _write_merged(path, merge) -> bool:
    """Read `path`, apply `merge(existing) -> (data, changed)`, write it safely
    (0600 for a new file, private .bak, retry if Cline saved meanwhile)."""
    for _attempt in range(3):
        signature = file_signature(path)
        data, changed = merge(load_json_file(path))
        if not changed:
            return False
        try:
            atomic_write_json(path, data, backup=True, expect_signature=signature)
            return True
        except ConcurrentModification:
            continue
    raise RuntimeError(f"{path} keeps changing while it is being updated - nothing was written, try again")


def _describe(info: dict[str, Any]) -> str:
    parts = []
    if info.get("contextWindow"):
        parts.append(
            f"context window {info['contextWindow']}, compacts near {info.get('maxInputTokens')} input tokens, "
            f"answers up to {info.get('maxTokens')}"
        )
    price = info.get("pricing")
    if price:
        parts.append(f"${price['input']:g} in / ${price['output']:g} out / ${price['cacheRead']:g} cached per 1M tokens")
    return f" ({'; '.join(parts)})" if parts else ""


def gateway_key(args: argparse.Namespace, settings: Any, llm: dict[str, Any], providers: dict[str, Any]) -> str:
    """This installation's key for the mcprack LLM gateway: the one Cline
    already has when the gateway still accepts it, otherwise a new one minted
    with the sync token (POST /api/v1/me/llm-key; the previous key of this
    host is revoked). The key is a mcprack credential, so it only ever goes to
    mcprack's own origin."""
    own = {origin_of(u) for u in (settings.url, *settings.trusted_origins)} - {None}
    if origin_of(llm["base_url"]) not in own:
        raise ValueError(
            f"mcprack advertises its LLM gateway at {llm['base_url']}, outside {settings.url} - "
            "no key is sent there"
        )
    entry = (providers.get("providers") or {}).get(llm["provider"]) if isinstance(providers, dict) else None
    current = (entry or {}).get("settings") or {} if isinstance(entry, dict) else {}
    key = current.get("apiKey") if isinstance(current, dict) else None
    same_url = str(current.get("baseUrl") or "").rstrip("/") == llm["base_url"].rstrip("/") if current else False
    if same_url and isinstance(key, str) and key.startswith("mcpk_"):
        if llm_key_works(llm["base_url"], key, allow_insecure=settings.allow_insecure):
            return key
        print("llm:       the gateway no longer accepts Cline's key (expired or revoked) - getting a new one")
    elif key == "none":
        print("llm:       Cline has the placeholder key 'none' (the gateway rejects it) - getting a personal key")
    if args.dry_run:
        print("llm:       would get a personal key for the LLM gateway (POST /api/v1/me/llm-key)")
        return key if isinstance(key, str) and key else "<new key>"
    try:
        created = create_llm_key(
            settings.url, settings.token, client="cline", host=socket.gethostname(),
            allow_insecure=settings.allow_insecure,
        )
    except McprackApiError as exc:
        if exc.status == 403:
            raise ValueError(
                "the sync token may not create LLM keys - create a new token with scopes config:read and "
                f"llm:access at {settings.url}/account/tokens (preset: client sync tool), then run configure again"
            ) from exc
        if exc.status == 404:
            raise ValueError(f"the LLM gateway is not enabled on {settings.url}") from exc
        raise
    print("llm:       got a personal key for the LLM gateway" +
          (f" (valid until {created['expires_at']})" if created.get("expires_at") else ""))
    return created["token"]


def warn_relay_access(agent: dict[str, Any], settings: Any) -> None:
    """Cline sends the sync token to the relay. A token without proxy:access
    syncs fine and then every server rejects it, which Cline reports as an
    OAuth problem - say so here instead."""
    relay = agent.get("relay")
    if relay and relay["auth"] == "bearer" and relay["token_ok"] is False:
        print(
            "warning:   this token has no scope proxy:access, so Cline cannot use the MCP servers - create a "
            f"token with it at {settings.url}/account/tokens (preset: terminal application or client sync tool "
            "on an OAuth instance) and save it with `mcprack-sync-cline configure`",
            file=sys.stderr,
        )


def sync_llm(args: argparse.Namespace, settings: Any) -> int:
    no_llm = getattr(args, "no_llm", False)
    try:
        agent = fetch_agent(settings.url, settings.token, allow_insecure=settings.allow_insecure)
    except McprackApiError as exc:
        if no_llm:
            return 0
        if exc.status == 404:
            print("llm:       this mcprack does not advertise an agent setup (older version) - skipped")
            return 0
        print(f"llm:       {exc}", file=sys.stderr)
        return 1
    warn_relay_access(agent, settings)
    if no_llm:
        return 0
    llm = agent["llm"]
    if agent["recommended_client"] != "cline":
        print(f"note:      mcprack recommends the '{agent['recommended_client']}' client, not Cline")
    if llm is None:
        print("llm:       mcprack advertises no LLM - provider settings left alone")
        return 0

    providers = providers_path()
    if llm.get("gateway") and not llm.get("api_key"):
        try:
            # A changed address is refused below anyway: no key minted for it.
            merge_provider(load_json_file(providers), {**llm, "api_key": "-"}, set_default=args.set_default)
        except EndpointChange:
            pass
        else:
            try:
                key = gateway_key(args, settings, llm, load_json_file(providers))
            except (McprackApiError, ValueError) as exc:
                print(f"llm:       {exc}", file=sys.stderr)
                return 1
            llm = {**llm, "api_key": key}
    if not llm.get("api_key"):
        llm = {**llm, "api_key": "-"}  # only reaches merge_provider's EndpointChange report
    try:
        _content, changes = merge_provider(load_json_file(providers), llm, set_default=args.set_default)
    except EndpointChange as exc:
        # Not an error of the sync (the servers are done): report and leave it.
        print(
            f"llm:       mcprack now advertises {exc.new} for {exc.provider}, Cline uses {exc.old} - "
            "NOT changed; run `mcprack-sync-cline sync --set-default` if you trust the new address",
            file=sys.stderr,
        )
        return 0
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    for change in changes:
        print(f"llm:       {change}")
    if not changes:
        print(f"llm:       {llm['model']} @ {llm['base_url']} already configured")
    if args.dry_run:
        return 0
    try:
        if changes:
            def merge(existing):
                data, again = merge_provider(existing, llm, set_default=args.set_default)
                return data, bool(again)

            _write_merged(providers, merge)
            print(f"wrote:     {providers}")
        if _write_merged(models_path(), lambda existing: merge_model_info(existing, llm)):
            print(f"wrote:     {models_path()}")
            for model_id, info in model_entries(llm).items():
                print(f"model:     {model_id}{_describe(info)}")
    except (ValueError, RuntimeError, EndpointChange) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    return run_cli(
        prog="mcprack-sync-cline",
        description=(
            "Keep Cline CLI in sync with mcprack: the MCP servers you selected "
            "(cline_mcp_settings.json) and the LLM mcprack recommends (providers.json). "
            "Honours CLINE_DIR."
        ),
        tool="cline",
        api_client="cline",
        servers_key="mcpServers",
        resolve_config_path=mcp_settings_path,
        argv=sys.argv[1:] if argv is None else argv,
        extra_types=frozenset({"streamableHttp"}),
        extra_keys=frozenset({"disabled"}),
        keep_local_keys=KEEP_LOCAL,
        extend_sync_parser=_extend_sync,
        transform_remote=add_token_header,
        after_sync=sync_llm,
        resolve_skills_dir=skills_dir,
    )


if __name__ == "__main__":
    raise SystemExit(main())
