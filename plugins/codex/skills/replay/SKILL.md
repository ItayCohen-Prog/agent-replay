---
name: replay
description: Search the local Agent Replay archive and inspect failure stats. Use when the user asks why past Codex or other agent sessions failed, or wants AGENTS.md improvements grounded in history.
---

# Agent Replay (WIP)

This skill is a stub. The MCP server is real; plugin packaging is not.

1. Call `search_sessions` with the user's words.
2. Call `failure_stats` for recurring failure categories.
3. Keep quotes short. Do not dump transcripts.
4. For config text, run `agent-replay suggest --target codex` and let the user review it.

You can also register the server without the plugin:

```bash
codex mcp add agent-replay -- agent-replay mcp
```
