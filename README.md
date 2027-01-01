# mcprack-sync-cline

Set up the **Cline CLI** (`cline`, Debian package `cline-client`) from a
[mcprack](https://github.com/VitexSoftware/mcprack) catalog in one step:

- the MCP servers you selected in mcprack → `~/.cline/data/settings/cline_mcp_settings.json`
- the LLM mcprack recommends (e.g. a local llama.cpp server) → Cline's
  `providers.json`, and its context budget in `models.json`
  (`contextWindow`, `maxInputTokens`, `maxTokens`)

### Context budget

Cline compacts the conversation once its estimate reaches 90 % of the
model's `maxInputTokens` (or of `contextWindow` when that is missing). It
estimates about 4 characters per token, while a local model's tokenizer (Qwen:
2.1 for JSON to 3.9 for Python) produces up to twice as many tokens - so with
`contextWindow` alone Cline compacted only after the server had refused the
request (`request (N tokens) exceeds the available context size`).

The sync therefore writes, for the advertised model:

| models.json | Value | From mcprack |
|---|---|---|
| `contextWindow` | the server's real limit (`llama-server -c`) | `RECOMMENDED_LLM_CONTEXT_WINDOW` |
| `maxInputTokens` | half of it by default | `RECOMMENDED_LLM_MAX_INPUT_TOKENS` |
| `maxTokens` | min(16384, window / 8) by default | `RECOMMENDED_LLM_MAX_OUTPUT_TOKENS` |

An older mcprack that advertises only the window gets the same defaults
computed here. Other keys of the entry (e.g. `supportsVision`) are kept.

Cline is mcprack's recommended agent. `$CLINE_DIR` is honoured, like Cline does.

## Install and set up

```bash
sudo apt install cline-client mcprack-sync-cline   # and/or cline-desktop
# the package points to https://mcp.vitexsoftware.com (/etc/mcprack/client.env)
# a personal API token from mcprack (Account → API tokens, preset "Client sync tool"),
# scopes config:read + llm:access (+ proxy:access when mcprack runs with OAuth)
mcprack-sync-cline configure   # asks for the token; --url selects another mcprack
mcprack-sync-cline sync --set-default
cline "which MCP tools do you have?"
```

Settings live in `~/.config/mcprack/client.env` (shared with the other
`mcprack-sync-*` tools). On a trusted private network with plain `http://`
use `configure --allow-insecure`.

## Sync

```bash
mcprack-sync-cline sync                 # servers + LLM
mcprack-sync-cline sync --set-default   # also make the LLM Cline's default provider
mcprack-sync-cline sync --no-llm        # servers only
mcprack-sync-cline sync --dry-run
mcprack-sync-cline status
```

- Only the `mcpServers` entries mcprack manages are touched; your own (local
  stdio) servers stay. On a managed entry, what *you* set in Cline -
  `disabled`, `autoApprove`, `alwaysAllow`, `timeout` - is kept.
- The advertised LLM becomes Cline's default provider only with
  `--set-default`, or when Cline has no default yet (fresh install). Other
  providers you configured stay as they are.
- Trust on first use: once Cline has an address for that provider, a plain
  (timer) sync never switches it to a different one - it warns instead. Run
  `sync --set-default` to accept the new address.
- Cline does not expand `${VAR}` in a server's URL or headers, so the file
  holds your personal access URL (or, with OAuth on mcprack, your token as an
  `Authorization` header). It is written `0600`; keep it private.
- Everything mcprack sends is validated first (`mcprack-client`): no
  `command`/`args`/`env`, same origin as `MCPRACK_URL`, no `${…}` references,
  sane LLM fields; otherwise nothing is written.

## Agent Skills

`sync` also writes the skills you selected in mcprack into `$CLINE_DIR/skills` (`~/.cline/skills`).
A skill directory you made yourself is never overwritten or removed; only the
skills mcprack put there are. Skip skills with `sync --no-skills`.

Scripts inside skills are programs your agent may run, so they are synced only
after `mcprack-sync-cline configure --allow-skill-scripts` on that machine.

## Server groups

Only the mcprack server groups you choose are registered, one entry
`mcprack-<group>` per group (create groups at `<mcprack>/groups`).

```bash
mcprack-sync-cline sync                 # asks which groups, then for confirmation
mcprack-sync-cline sync --group NAME    # no questions; repeatable
```

The choice is remembered. Unattended runs use it and never add a group by
themselves; without a confirmed choice they change nothing. After a sync in a
terminal you are offered the hourly systemd user timer.

## Automatic updates

```bash
systemctl --user enable --now mcprack-sync-cline.timer
```

## Windows

In PowerShell:

```powershell
winget install --id astral-sh.uv -e
```

Then in a new PowerShell window, where `uv` is on `PATH`:

```powershell
uv tool install mcprack-sync-cline
uvx mcprack-sync-cline configure --url https://mcprack.example.com
uvx mcprack-sync-cline sync --set-default
```

`configure` asks for your personal API token; do not put it on the command line.
A `sync` in a terminal offers an hourly scheduled task. To remove it:

```powershell
schtasks /Delete /TN mcprack-sync-cline /F
```

- Synced configuration: `%USERPROFILE%\.cline\data\settings\`
- Tool settings, including the token: `%USERPROFILE%\.config\mcprack\client.env`

These files are protected by the permissions of your user profile; there are no
Unix file modes on Windows.

## License

MIT
