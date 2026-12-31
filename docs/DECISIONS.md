# Agent Replay design decisions

## Build on the archive

[Cursor's scaffold](https://github.com/ItayCohen-Prog/session-viewer/tree/cursor/agent-replay-scaffold-1c33)
already understands Session Viewer's normalized message kinds, inherited history
and hidden mirrors. We fast-forwarded to that scaffold. A second
ingestion pipeline would have to keep up with every upstream parser. Use the
query-only SQLite reader, never touch collector state, and keep replay results
separate. Full-text search inherits the existing FTS exclusions. Treat excerpts,
titles and project names as private even after best-effort masking. Never enable
a provider based on Session Viewer's label settings.

## Count observations and evaluate outcomes separately

[MAST](https://arxiv.org/abs/2503.13657) used human annotation to classify
multi-agent failures. We cannot infer intent or root cause from a shell exit
status. Retain nine observable signal IDs, evidence and sequence numbers. Rank
categories by distinct affected sessions to prevent retry loops dominating the
report, and show raw hits separately. Compaction, an unfinished turn and a
failing test that later passed can all be benign. A user can inspect the turn in
the reader before promoting it. Evaluate the rules on labelled synthetic
positives and confounders. These checks say nothing about population precision.

## Curate the contract

[SWE-bench](https://arxiv.org/abs/2310.06770) pairs a problem with a concrete
codebase and executable checks. [OpenAI's later audit](https://openai.com/index/why-we-no-longer-evaluate-swe-bench-verified/)
found both contamination and tests that reject valid solutions, even in a
reviewed benchmark. A transcript rarely records the exact starting tree. The
scaffold's final-answer substring grader could reward a confidently wrong
answer. Extract the prompt at the selected turn, require an explicit outcome
before execution, and keep expected answers and tests out of the solver input.
Use a versioned, self-contained UTF-8 file snapshot with optional Git provenance.
Explicitly selected committed blobs avoid shipping the user's dirty checkout,
credentials or unrelated files. Review the prompt, starting state and oracle.
Use a failing control and a known-good solution. Prefer behavioral tests where
several implementations would be valid. Reserve literal checks for literal
requirements. Model judges can handle subjective goals but add calibration,
privacy and reproducibility costs. Leave subjective drafts for human review.

## Run small, isolated trials

[Harbor](https://docs.harborframework.com/tasks/verifier) supports separate
verifier environments. [Inspect](https://inspect.aisi.org.uk/sandboxing.html)
distinguishes sandboxed work from provider calls and warns about shared kernels.
Use fresh OCI containers with no host mounts for local agents and executable
checks. Only bounded text crosses the boundary. Keep the image under operator
control, resolve it locally, disable [networking](https://docs.docker.com/engine/network/drivers/none/),
limit [resources](https://docs.docker.com/engine/containers/resource_constraints/)
and drop capabilities ([Podman run](https://docs.podman.io/en/stable/markdown/podman-run.1.html)).
Do not silently fall back to host execution. Bubblewrap needs a carefully built
[filesystem and security policy](https://github.com/containers/bubblewrap/blob/main/README.md)
and depends on host tools. A Git worktree alone shares host permissions.
For adversarial workloads use a disposable VM. These lightweight tasks target
reviewed regressions, not malicious benchmark submissions.

A single adapter contract lets an offline program, imported agent result or
explicit [chat completions endpoint](https://developers.openai.com/api/reference/cli/resources/chat/subresources/completions/methods/create)
solve the same task. This avoids mounting live Claude, Codex or Gemini profiles
inside a sandbox. Imported results have no measured inference time. A remote
request is opt-in, outside the container, and receives the reviewed problem and
files. No arbitrary archived commands, environment variables or grader text are
forwarded. No guessed price list. Record actual usage when supplied and keep
missing cost distinct from zero.

A completed solver response with invalid candidate JSON still consumes time and
tokens. Count it as a failed attempt, preserving provider metrics. A transport
failure has no candidate to grade. [HTTPX read timeouts](https://www.python-httpx.org/advanced/timeouts/)
limit inactivity between chunks and allow indefinitely slow headers. Even an
async deadline can stall while shutting down [resolver threads](https://docs.python.org/3/library/asyncio-eventloop.html#asyncio.loop.getaddrinfo).
Use a [time-limited child process](https://docs.python.org/3/library/subprocess.html#subprocess.run)
for the complete exchange. The extra startup time counts toward latency. Pass
credentials and the reviewed request through stdin, never command arguments.

## Grade the submitted module

[Python import resolution](https://docs.python.org/3/reference/import.html)
consults the module cache before the file search path. Appending a workspace to
that path can silently test the standard library instead of a submitted module.
Prepare the isolated verifier first, then drop cached names corresponding to
workspace modules and give the workspace priority. Reject ambiguous builtin,
frozen and conflicting namespace imports. Check the runtime search path before loading a submitted namespace. A [regular package wins over namespace portions](https://peps.python.org/pep-0420/#specification) even when that package has never been imported. Keep the adapter's own imports separate.

## Measure instruction changes

[An efficiency study](https://arxiv.org/abs/2601.20404) reports lower median
runtime with AGENTS.md. [A broader evaluation](https://arxiv.org/abs/2602.11988)
reports increased cost and often worse success. Both effects are plausible.
Propose small, evidence-linked rules for review. Never edit the user's config.
Compare the same task and solver with and without the proposed rule, repeating
trials and recording regressions, errors and costs. As in [Anthropic's guidance](https://www.anthropic.com/research/demystifying-evals-for-ai-agents),
keep trial outcomes separate from harness failures. In Python checks, attribute
exceptions in workspace code and imports from that code to the candidate.
A syntax error in the verifier or failure entirely outside the workspace is
a grader error unless the verifier explicitly raises an assertion. File and
stack provenance are a heuristic for reviewed tests, not a security boundary. A small local comparison
is descriptive. Validate on held-out tasks before adopting a rule.

## One protocol, host-specific packaging

Use the [Python SDK](https://py.sdk.modelcontextprotocol.io/) for stdio and schema
validation. [MCP's trust model](https://modelcontextprotocol.io/specification/2026-07-28)
requires control over data access and execution. Default to bounded archive
queries and run inspection. Omit titles from MCP responses even when searchable.
The collector can derive a title verbatim from a user turn, and credential masking
cannot remove arbitrary personal details. Keep evidence in the local reader. Allow execution only with a local operator-selected
suite and solver. Keep HTTP read-only. Package [Claude Code](https://code.claude.com/docs/en/plugins/install)
and [Codex](https://developers.openai.com/plugins/build/plugins) marketplaces.
[T3 Code supports agent tools over MCP](https://github.com/pingdotgg/t3code/blob/main/docs/user/tools.md).
The [native plugin proposal](https://github.com/pingdotgg/t3code/discussions/31472)
is a separate build. Ship the supported stdio integration instead of a
non-loadable manifest. Comparing the settings example with the launch descriptor
cannot show that T3 loads it. The acceptance check boots a disposable T3 server
with that file and calls a tool from a thread. Only the model is scripted, so it
needs no account and cannot touch the live T3 profile.
