# T3 Code

Agent Replay uses T3 Code's [supported agent tools interface](https://github.com/pingdotgg/t3code/blob/main/docs/user/tools.md). This is an MCP integration for agents in T3. There is no separate desktop panel or dependency on an experimental T3 build.

T3 Code also loads the Claude Code plugins on the same machine, so Claude threads already have the tools if you installed [that plugin](../README.md#claude-code). Adding the server below then lists every tool twice in them. Add it when you have not installed the plugin, or when you want the tools in threads of other providers, such as Cursor or Grok.

1. Install the CLI on the selected T3 environment. Open **Settings → Tools → Add server**.
2. Name it `agent-replay`. Select command / stdio. Set the command to the absolute path printed by `command -v agent-replay`, with one argument `mcp`. No keys are required.
3. Start a new agent session. Ask it to call `failure_stats` for the last 20 sessions and `eval_runs` for the latest result.

[Transport example](mcp-settings.snippet.json) shows the typed stdio shape used by the December 22 nightly. In hosts accepting flat MCP entries the [shared launch descriptor](../agent-replay/.mcp.json) carries the same command. Prefer the UI, which writes the correct form for your build. If tools do not appear, verify the CLI path on that environment and restart the agent session.
