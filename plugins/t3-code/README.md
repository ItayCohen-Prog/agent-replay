# T3 Code integration (WIP)

T3 Code already loads MCP servers from **Settings → Tools** or from
`~/.t3/userdata/settings.json`. Merge [`mcp-settings.snippet.json`](mcp-settings.snippet.json)
into that file so agents running inside T3 can call `search_sessions` and
`failure_stats`.

A native T3 plugin (`t3-plugin.json` plus a server half) is sketched in
[`t3-plugin.json`](t3-plugin.json) only. Do not drop that file onto Settings →
Plugins yet: it has no server entry, and the plugin surface may still change.

Session Viewer already archives T3 threads (`source = t3`). Agent Replay mines
those sessions the same way it mines Claude Code and Codex.
