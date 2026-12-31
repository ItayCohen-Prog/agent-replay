# Codex plugin (WIP)

Compatibility layout (`.codex-plugin/plugin.json`, `skills/`, `.mcp.json`).
A portable Agent Plugins `plugin.json` at the plugin root is a later packaging
step; see `docs/ROADMAP.md`.

Until the plugin is published, add the MCP server directly:

```bash
codex mcp add agent-replay -- agent-replay mcp
```

Or point a project at `.codex/config.toml`:

```toml
[mcp_servers.agent-replay]
command = "agent-replay"
args = ["mcp"]
```
