# Claude Code plugin (WIP)

Load from a checkout:

```bash
claude --plugin-dir ./plugins/claude-code
```

Then `/mcp` should list `plugin:agent-replay:agent-replay` once the
`agent-replay` command is on `PATH`.

Validate with `claude plugin validate ./plugins/claude-code` when that CLI is
available. This folder is not submitted to a marketplace.
