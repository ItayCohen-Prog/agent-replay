# Agent Replay roadmap

Session Viewer already archives, indexes, searches and maps local coding-agent
sessions. Agent Replay is the product built on that archive: find where agents
fail, turn those sessions into reproducible evals, suggest config changes, and
expose the archive to Claude Code, Codex and T3 Code.

This document is the plan from the current scaffold to that product. Dates are
intentionally absent; each milestone is done when its checks pass.

## Current scaffold (this branch)

Done:

- `session_viewer` is unchanged in behaviour: collect, index, embed, map, search, UI.
- `agent_replay` reads the index read-only.
- Heuristic failure taxonomy and `agent-replay report`.
- Eval task JSON extracted from a session, with a contains-grader or a manual grader.
- Runner interface with stubs for Claude Code, Codex and Gemini CLI.
- Config suggestion templates for `CLAUDE.md`, `AGENTS.md` and `.cursor/rules`.
- Read-only MCP server with `search_sessions` and `failure_stats`.
- WIP plugin skeletons under `plugins/`.
- Synthetic fixtures and tests. No real transcripts in git.

Not done: live agent re-runs, model graders, UI, published plugins.

## Milestone 1 — Trustworthy mining

Goal: failure labels a reviewer can defend.

- Score the heuristic miner against a labelled synthetic set (precision / recall per category).
- Add a second pass that uses nearby tool names and exit codes already stored on messages, still without a network call.
- Persist mine results in a side table or JSON cache so `failure_stats` does not rescan a large archive on every call. The collector remains the only writer of session rows; mine cache writes stay in Agent Replay's own file.
- CLI: `agent-replay report --source claude-code --category tool_error`.

Exit: labelled fixture suite checked in; report on a 1k-session synthetic index finishes quickly; Session Viewer tests still pass.

## Milestone 2 — Reproducible evals

Goal: a session becomes a task another machine can re-run.

- Task format version field, expected artifacts (files the original session wrote), and a worktree recipe (repo URL or local path, commit, dirty-tree policy).
- Graders: contains, regex, command exit code, file snapshot. Manual grader stays for open-ended tasks.
- `agent-replay extract --failed` writes a task pack from sessions the miner flagged.
- Never copy secrets from transcripts into task files; reuse Session Viewer's masker.

Exit: extract → save → load → grade a fixture task in CI with no network.

## Milestone 3 — Live runner

Goal: stub adapters become real, bounded re-runs.

- Claude Code (`claude -p`), Codex (`codex exec`) and Gemini CLI adapters that run in a fresh worktree, with a timeout and a captured transcript.
- Re-index the new transcript through Session Viewer's parsers so mining works on the replay too.
- Compare original vs replay with the task grader; write a run record next to the task pack.
- Default is dry-run / stub; live runs require an explicit flag.

Exit: one synthetic task re-runs against a fake adapter in CI; live adapters documented and covered by a skipped-unless-installed test.

## Milestone 4 — Config suggestions that cite evidence

Goal: suggestions a human can accept or reject line by line.

- Cluster recurring failures by project and by category.
- Each suggested rule cites session ids and short evidence, not a generic template only.
- Diff against the repo's current `CLAUDE.md` / `AGENTS.md` / Cursor rules and skip lines already present.
- Optional model rewrite of the suggestion text, off by default, using the same key Session Viewer already uses for labels.

Exit: `agent-replay suggest` on the fixture index produces cited, non-duplicative lines.

## Milestone 5 — MCP and plugins

Goal: agents can query the archive from the tools they already run in.

- MCP: add `get_session` (metadata + short digest, not the full transcript by default) and `list_failures`.
- Keep the server read-only and localhost / stdio only.
- Claude Code plugin: validate with `claude plugin validate`, document `--plugin-dir` install.
- Codex plugin: ship both the compatibility layout and a portable Agent Plugins manifest.
- T3 Code: MCP settings remain the supported path until a native plugin API is stable; then add a real server half.

Exit: each host can list tools and call `search_sessions` against a fixture index.

## Milestone 6 — Product surface

Goal: the failure map is visible without reading CLI output.

- Session Viewer UI pages: failure overview, session hits, task pack browser.
- Keep the existing map, browse, messages and search views working.
- README screenshots from synthetic data only.

Exit: UI tests or a recorded walkthrough on fixture data; no real archive required.

## Out of scope until the milestones above land

- Hosted / multi-user service. Agent Replay stays local-first.
- Training or fine-tuning models on user transcripts.
- Writing back into Claude Code, Codex or Cursor config without a human applying the diff.
- Committing real session archives, indexes or API keys.
