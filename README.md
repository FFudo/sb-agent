# SilverBullet Note Agent

A self-hosted agent that manages a [SilverBullet](https://silverbullet.md) space using a local LLM
(llama.cpp `llama-server` or Ollama, OpenAI-compatible API).

- Talks to SilverBullet **only** through its built-in MCP server (Streamable HTTP + OAuth 2.1).
- The program decides every step; the LLM only does narrow, schema-validated tasks.
- Never destroys content: local backup before every change, every change logged, tags only added.

What it does:

| Feature                                                        | How you use it                                                               |
| -------------------------------------------------------------- | ---------------------------------------------------------------------------- |
| **Map** of the whole space (tags, links, one-line summaries)   | always on; `agent map` prints it, `map.publish_page` writes `Agent/Map`      |
| **Import** Markdown notes: filed into a folder, tagged, linked | `agent import notes/*.md`, the LAN upload page, or drop a page into `Inbox/` |
| **Fix** spelling, grammar and formatting of a page             | command _Agent: Fix this page_ (sets `agent: fix`), or `agent fix "Page"`    |
| **Restore** any page the agent changed                         | `agent restore "Page"`                                                       |

## Development quick start

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
cp config.example.yaml config.yaml   # edit URLs
pytest
agent check
```

## Configuration

One YAML file (`-c path`, `$SBAGENT_CONFIG`, `./config.yaml` or `/config/config.yaml`). Every key
can be overridden with `SBAGENT__<SECTION>__<KEY>` environment variables, values parsed as YAML
(`SBAGENT__LLM__EXTRA_PARAMS='{reasoning_effort: low}'`). See [config.example.yaml](config.example.yaml).

### LLM server notes

| Server                   | `llm.base_url`         | Thinking control (`llm.extra_params`)                         | Context                                     |
| ------------------------ | ---------------------- | ------------------------------------------------------------- | ------------------------------------------- |
| llama.cpp `llama-server` | `http://host:8080/v1`  | `chat_template_kwargs: {enable_thinking: false}` (Qwen3 etc.) | `-c 16384` on the server                    |
| Ollama                   | `http://host:11434/v1` | gpt-oss: `reasoning_effort: low` (cannot be fully disabled)   | `OLLAMA_CONTEXT_LENGTH=16384` on the server |

If the LLM sits behind a reverse proxy that requires a bearer token (e.g. Traefik), set
`llm.token` (or `SBAGENT__LLM__TOKEN` in `.env`); it is sent as `Authorization: Bearer …`.
Leave it empty or out when the server needs no auth.

`<think>` blocks and `reasoning_content` / `reasoning` fields are stripped automatically.
`agent check` warns if the server's context is smaller than `llm.context_size`.

## Logging in to SilverBullet (OAuth)

The agent uses OAuth 2.1 with PKCE and dynamic client registration. You log in once in a browser;
tokens are stored in `<data_dir>/oauth_tokens.json` (mode 0600) and refreshed automatically.
When a refresh is no longer possible, the service logs
`SilverBullet login required … Run agent login` and keeps running without touching anything.

```bash
agent login            # Docker: docker compose run --rm -p 8765:8765 agent login
```

1. The command prints an authorization URL. Open it in any browser on your LAN.
2. Log in to SilverBullet, tick the space(s) the agent may use, click **Allow**.
3. The browser is redirected to `http://localhost:8765/callback?code=…`.
   - Agent on the **same machine** as the browser (or an SSH tunnel
     `ssh -L 8765:localhost:8765 agent-vm`): login completes automatically.
   - Agent on **another VM / in Docker** (the usual case): the page fails to load. That's expected —
     copy the full URL from the address bar and paste it into the terminal.
4. `agent login --force` discards old tokens and logs in again. Connected apps can be revoked in
   SilverBullet under Profile → Connected apps.

## Commands

| Command                                                             | What it does                                                                                     |
| ------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------ |
| `agent login [--force]`                                             | Browser login (see above)                                                                        |
| `agent check [--only mcp\|llm]`                                     | Tests OAuth, MCP tools, page access via Lua, LLM reachability, model, context and JSON output    |
| `agent setup [--force]`                                             | Creates `Agent/Rules` and `Library/Agent/Commands` if missing (`--force` updates the commands)   |
| `agent map [--no-llm] [--publish]`                                  | Syncs the map (and summaries) and prints an overview: folders, tags, untagged and unlinked pages |
| `agent import FILE\|DIR … [--folder F/]`                            | Imports Markdown files; the LLM picks the folder unless `--folder` is given                      |
| `agent fix "Page"`                                                  | Fixes one page now (also works without the flag)                                                 |
| `agent restore` / `agent restore "Page" [--list] [--version-id ID]` | Lists backups / restores the latest (or given) backup                                            |
| `agent serve`                                                       | The service: everything below, continuously                                                      |
| `agent tools [--out docs/mcp-tools.json]`                           | Dumps the MCP tool list and input schemas                                                        |
| `agent call TOOL '{json}' [--allow-write]`                          | Debug: one raw MCP call                                                                          |

`-n/--dry-run` (or `dry_run: true`) prints diffs instead of writing, for every command.

## How it works

**The program decides, the LLM only answers narrow questions** (summarise this, which of these
tags, which of these pages, which of these folders, fix this paragraph), each with a JSON schema.
Prompts live in [src/sbagent/prompts](src/sbagent/prompts) and can be overridden (`paths.prompts_dir`).

**Safety rules**, enforced in one place ([writer.py](src/sbagent/writer.py)):

- Writes only below `silverbullet.write_prefixes` (if set), never to `protected_prefixes`
  (`Library/`, `Agent/`) except the agent's own pages.
- Before every change the old text is saved to `<data_dir>/backups/<page>/<id>.md`.
- Every change is listed in `<data_dir>/changes.jsonl` and on the monthly page `Agent/Log/YYYY-MM`.
- Pages are replaced atomically (`edit` with the full old text), so a page edited in the meantime
  is never overwritten. Imports never overwrite: an existing name gets ` (2)`.
- Tags are only ever added (at most `tags.max_new_per_note` brand-new ones per note, synonyms
  mapped to the first entry of their group); the frontmatter style (`tags: a, b`) is kept.
- `agent: off` in a page's frontmatter: the agent never changes that page.

**Fixing** splits the page into parts; code blocks, tables and frontmatter are never sent to the
LLM. A corrected part is only accepted if it is ≥ `fix.similarity_threshold` similar to the original
and keeps every `[[link]]`, `#tag`, URL, `` `code` `` and `${…}` expression; otherwise the original
stays. Flow: `agent: fix` → `agent: fixing` → flag removed. With `linking.on_fix`, plain mentions of
related pages are turned into links.

**Importing** files a note into an existing folder (or the top level), adds `source: import`,
tags and links (`linking.on_import`; `linking.related_section` adds a _Related_ list). With
`write_prefixes` set, imports go below the first prefix (`Test/Garten/Note`), so you can try it
safely on your real space.

**The inbox**: pages in `Inbox/` are imported once they haven't changed for one poll interval,
then removed from the inbox (backup kept). `Inbox/` must be in `write_prefixes` (if you use them).

**Rules page** `Agent/Rules`: plain sentences passed to the LLM for filing, tagging and linking
("Recipes go into Rezepte/"). The agent creates it once and never changes it.

**Commands** (`Library/Agent/Commands`, Space Lua): _Agent: Fix this page_, _Agent: Leave this
page alone_, _Agent: Allow this page_. Reload SilverBullet in the browser after `agent setup` so the commands appear.

### Service and upload page

`agent serve` runs one loop: every cycle it syncs the map (only changed pages are read) and
handles uploads; fixes flagged pages every `fix.poll_interval_seconds`, imports the inbox every
`import.poll_interval_seconds`, and refreshes summaries every `map.poll_interval_seconds`. If
SilverBullet or the LLM is down, or the login expired, it logs that and keeps retrying.

With `web.enabled` and a `web.token`, `http://<agent-vm>:8090/` is an upload page (Markdown files,
max 2 MB each) and `/health` returns JSON status. Keep it on the LAN. The service also writes
`<data_dir>/heartbeat.json`, which the Docker healthcheck uses.

### First run against the real space

```bash
agent check                      # all OK, including "Page listing (lua)" and "Page read (lua)"
agent map --no-llm               # read-only
agent setup                      # creates Agent/Rules and Library/Agent/Commands
agent -n import some-note.md     # dry run: shows where it would go and the diff
agent import some-note.md        # with write_prefixes [Test/, Agent/, Library/Agent/] → Test/...
agent fix "Test/…"               # then look at Agent/Log and `agent restore "Test/…" --list`
```

## Docker

```bash
cp config.example.yaml config.yaml          # edit URLs
echo "SBAGENT__WEB__TOKEN=$(openssl rand -hex 16)" >> .env
docker compose build
docker compose run --rm -p 8765:8765 agent login
docker compose run --rm agent check
docker compose run --rm agent setup
docker compose up -d                        # runs `agent serve`
```

Data (tokens, map, backups, logs) lives in the `agent-data` volume at `/data`. The container runs as
the unprivileged user `agent` (uid 10001) and has a healthcheck. Bind port 8090 to the VM's LAN
address. If your LAN DNS isn't reachable from Docker, add `extra_hosts` entries (see
`docker-compose.yml`). An example GPU `llama-server` for the LLM VM is in
[deploy/llama-server.compose.yml](deploy/llama-server.compose.yml).

Restore inside Docker: `docker compose run --rm agent restore "Page"`.
