# Agent Replay plugins (WIP)

These folders are skeletons. They show how Claude Code, Codex and T3 Code will
load the read-only MCP server (`agent-replay mcp`) and a short skill that tells
the agent when to call it.

Nothing here is published to a marketplace yet. Install from this checkout
while the packaging is unfinished.

| Folder | Host | Status |
|---|---|---|
| [`claude-code/`](claude-code/) | Claude Code plugin (`--plugin-dir`) | skeleton: manifest, skill, `.mcp.json` |
| [`codex/`](codex/) | Codex / ChatGPT plugin compatibility layout | skeleton: `.codex-plugin/plugin.json`, skill, `.mcp.json` |
| [`t3-code/`](t3-code/) | T3 Code MCP settings (plugins API still settling) | skeleton: settings snippet + notes |

The MCP server itself lives in `src/agent_replay/mcp_server.py`. It exposes two
read-only tools: `search_sessions` and `failure_stats`.

Prerequisite: a Session Viewer index (`session-viewer run`) and the
`agent-replay` command on `PATH` (`.venv/bin` after `uv sync`).
