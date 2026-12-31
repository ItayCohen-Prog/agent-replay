---
description: Search the local Agent Replay archive and inspect failure stats. Use when the user asks why past agent sessions failed, wants a similar earlier session, or asks for CLAUDE.md improvements grounded in history.
---

# Agent Replay (WIP)

This skill is a stub. The MCP server is real; marketplace packaging is not.

1. Call the `search_sessions` tool with the user's words.
2. Call `failure_stats` when the question is about recurring failures.
3. Do not paste full transcripts into the reply. Quote short snippets only.
4. Config suggestions still come from `agent-replay suggest --target claude`, not from this skill.

The server is read-only. It never writes the archive or the index.
