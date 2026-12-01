"""mcprack-sync-cline: Cline CLI's MCP servers and LLM from mcprack."""

from __future__ import annotations

import argparse
import re
import sys
from typing import Any
from urllib.parse import urlsplit

from mcprack_client.api import McprackApiError, fetch_agent
from mcprack_client.cli import run_cli
from mcprack_client.validate import origin_of, transport_is_acceptable
from mcprack_client.write import ConcurrentModification, atomic_write_json, file_signature, load_json_file

from .paths import mcp_settings_path, models_path, providers_path
from .provider import EndpointChange, merge_model_info, merge_provider, token_budget

# Relay routes that carry no credential of their own (OAuth / Bearer mode).
# Cline does not expand ${VAR}, so for these the token is written as a header.
_TOKENLESS = re.compile(r"/proxy/mcp/(aggregate|\d+)/?$")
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


def sync_llm(args: argparse.Namespace, settings: Any) -> int:
    if getattr(args, "no_llm", False):
        return 0
    try:
        agent = fetch_agent(settings.url, settings.token, allow_insecure=settings.allow_insecure)
    except McprackApiError as exc:
        if exc.status == 404:
            print("llm:       this mcprack does not advertise an agent setup (older version) - skipped")
            return 0
        print(f"llm:       {exc}", file=sys.stderr)
        return 1
    llm = agent["llm"]
    if agent["recommended_client"] != "cline":
        print(f"note:      mcprack recommends the '{agent['recommended_client']}' client, not Cline")
    if llm is None:
        print("llm:       mcprack advertises no LLM - provider settings left alone")
        return 0

    providers = providers_path()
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
            budget = token_budget(llm)
            print(
                f"wrote:     {models_path()} (context window {budget['contextWindow']}, "
                f"compacts near {budget['maxInputTokens']} input tokens, answers up to {budget['maxTokens']})"
            )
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
    )


if __name__ == "__main__":
    raise SystemExit(main())
