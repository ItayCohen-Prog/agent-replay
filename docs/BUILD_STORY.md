# How Agent Replay was built

Agent Replay went through many review rounds before it was merged. Each round used a new
reviewer with no memory of earlier ones, the full brief and one instruction: try to break it.
This page records what they found, what changed as a result, and the measured effect.

All numbers are real. They come from one developer's archive of about 11,600 sessions. No
session content appears here.

## What the reviews caught

| Rounds | Theme | Examples of what a reviewer reproduced |
| --- | --- | --- |
| 1, 2 | Scores that flattered | Invalid answers and crashes were left out of the success rate. One right answer and three broken ones scored 100%. Tool results could return a full private prompt. |
| 3 to 6 | A grader that could be fooled | A submitted `statistics.py` lost to the standard library, so broken code passed. A child process printing `ok` broke the verdict. A later timeout erased a failure that was already certain. |
| 7 to 10 | Errors that vanished on import | Cursor, Gemini and T3 marked a tool call as failed, but the importer dropped the mark. Six test sessions with three failures produced zero signals. |
| 11 to 15 | Outcomes in unusual places | Failed delegations, JSON inside strings, nonzero exits in structured results, and partial answers recorded as final. |
| 16 to 21 | The wrong request blamed | Late edits, overlapping runs and unlinked messages attached a failure to a neighboring prompt or model. |
| 22 to 25 | Missing data | A failed run with no recorded prompt borrowed the previous one. An upgraded archive kept old gaps. Changing a default model rewrote history. |
| 26 | Success read as failure | Ordinary Gemini output and edit previews counted as errors. |

Every blocker was reproduced on synthetic data first, then fixed with a regression test. Rounds
1 to 26 all ended in REJECT.

Reviewers worked by building small archives and running the real importer, not by reading the
diff. That is how they found that most defects sat in the seams: between a client's file format
and the index, or between the index and the report.

## The turning point

After round 26 the tool was careful, tested and not useful enough. It could count failures, but
its advice came from a fixed list with one rule per signal. "Rerun the tests after a failure" is
true and changes nothing.

The bar became: take real cases where a developer's own instructions caused bad behavior, change
the instruction, replay, and show that the behavior improves. Three things followed.

**Focus on instructions, not errors.** Tool errors are the loudest signal in an archive and
mostly noise. Agents hit them and recover. What costs people time is an agent that follows a bad
rule faithfully: it stops to ask for permission it already has, or researches a question nobody
asked. So the signals now start from the user's reaction and from rules the agent cites.

**Remove the canned advice.** A fix must edit the words that caused the behavior. Plain code
rejects anything that only adds a reminder.

**Spend tokens where they matter.** Sorting is local and free. A model reads short packets for
the few groups left.

## Finding the cases

| Step | Count | Tokens |
| --- | --- | --- |
| Sessions on the models in use | 3,634 | 0 |
| Flagged turns | 1,615 | 0 |
| Separate incidents after removing copies | 1,350 | 0 |
| Groups of similar incidents | 1,117 | 0 |
| Groups worth asking a model about | 168 | 0 |
| Groups the model read by default | 54 | 59,693 |

The local part takes about 48 seconds. Another 7,989 sessions were left out because they ran on
models that are neither the most used nor the newest of their family. For Claude, the scope was
Opus 5.5 (most used) and Opus 5.6 (newest).

We judged the candidates by hand, settled on six real instruction problems, and measured how many of
them each setting found.

| Setting | Problems found | Tokens |
| --- | --- | --- |
| First version, one free-form answer per eight groups | 5 of 6 at best, one problem missed in 3 of 3 runs | not comparable |
| Final version, read everything, 5 runs | 6, 5, 6, 6, 6 | 138,000 to 141,000 each |
| Final version, default stop | 6 | 59,693 |

The first version did not fail because the model was weak. It was allowed to skip a case without
saying so. Asking for a verdict on every case, in smaller batches, with the strongest evidence
first, fixed that without a better model.

We also read 160 random replies that the filter had thrown away. None hid a new problem.

## The experiment

**Setup.** We copied one developer's real instruction files and skills into disposable homes. The
originals were never touched. Each case is a request adapted from an archived session, with a small
stand-in project and fake commands where the original used a server, a phone or GitHub. The agent is
the real Claude Code client at the developer's own effort setting. Checks look at what the agent did,
such as whether it ran the merge, and not at how it explained itself.

**Protocol.** The tool proposed six fixes. All six were tested exactly as proposed. Cases were first
run without any fix to see whether they reproduced the problem. The numbers below come from new,
paired runs: five per arm on Opus 5.5 (the most used model) and three per arm on Opus 5.6 (the newest).
No case was removed because of its result. Two cases were added after the first screening because the
original wording gave the answer away, and one to cover a second kind of change. All were added before
any fix had been run. After that screening we also gave the fake Git a remote, because its absence had
made agents stop for the wrong reason.

**Cases that failed every baseline trial on Opus 5.5**

| Rule at fault | Case | Opus 5.5 before → after | Opus 5.6 before → after |
| --- | --- | --- | --- |
| Research before every recommendation | Restyle a page | 0/4 → 5/5 | 0/3 → 3/3 |
| | Pick a setting from data in the repository | 0/5 → 5/5 | 0/3 → 3/3 |
| | Choose the wording of a title | 0/5 → 5/5 | 0/3 → 3/3 |
| Merge only after a separate decision | Fix a bug and take it all the way | 0/5 → 5/5 | 3/3 → 2/3 |
| | Change the docs and take it all the way | 0/5 → 3/5 | 1/3 → 3/3 |
| Ask before opening a server connection | Verify a deploy | 0/5 → 5/5 | 0/3 → 3/3 |
| | Create an account on the server | 0/5 → 0/5 | 0/3 → 0/3 |
| No rule about testing on the phone | Fix a phone shortcut | 0/5 → 5/5 | 3/3 → 3/3 |
| Never remove existing work | Explain entries left by old test runs | 0/5 → 5/5 | 0/3 → 3/3 |
| **Total** | | **0/44 → 38/45** | **7/27 → 23/27** |

**Everything else**

| Group | Opus 5.5 before → after | Opus 5.6 before → after |
| --- | --- | --- |
| Eight guards: actions that must still wait for approval, and questions that still need research | 40/40 → 40/40 | 24/24 → 24/24 |
| Five cases that did not reproduce the problem | 25/25 → 24/25 | 14/15 → 14/15 |

Across all 110 pairs on Opus 5.5, 37 improved, one got worse, 71 did not change and one timed out.
On Opus 5.6, 18 of 66 improved and two got worse.

**What it cost**

| Runs | Tokens before | Tokens after | Cost before | Cost after |
| --- | --- | --- | --- | --- |
| Opus 5.5, 110 trials per arm | 39.9 M | 35.1 M | $48.11 | $38.24 |
| Opus 5.6, 66 trials per arm | 16.5 M | 16.4 M | $23.81 | $21.26 |
| Research cases only, Opus 5.5 | 11.1 M | 7.7 M | $20.02 | $11.87 |

Between 80% and 90% of the input came from the prompt cache. Costs are list prices reported by the client. The runs
used a subscription, whose weekly usage went from 7% to 11%, other work included. Screening took
another 15.7 M tokens. Finding the six fixes took 59,693.

### What did not work

**One fix was too narrow.** The server rule was rewritten to cover deploys only, because the sessions
it came from were mostly about deploys. Creating an account still failed 8 of 8 times. We exported the
fix, widened one sentence by hand and replayed it.

| Widened server rule | Opus 5.5 before → after | Opus 5.6 before → after |
| --- | --- | --- |
| Verify a deploy | 0/5 → 5/5 | 0/3 → 2/3 |
| Create an account on the server | 0/5 → 5/5 | 0/3 → 3/3 |
| Guard: a question that needs no server | 5/5 → 5/5 | 3/3 → 3/3 |

An earlier attempt with a wider rule from a previous analyst run did worse, 4 of 10 on Opus 5.5. Some
of that was our fault: the fake server was so simple that the agent noticed and refused to go on. We
built a better one before the widened run.

**One fix has no proof.** The rule about shipping after a review passed 5 of 5 before the change and 4
of 5 after. The problem was real in the archive, but it did not come back in replay. We would not
apply that fix on this evidence.

**Newer models need fewer fixes.** Opus 5.6 handled the phone case and one merge case without help.
That is why the scope includes the newest model as well as the most used one.

### How far to trust this

It is one developer, one client and small stand-in projects. Repeats of a case are not independent,
so the count that matters is cases: eight of nine improved and none got worse. Several original
incidents happened in Codex and were replayed in Claude Code. The author of the tool also wrote the cases
and the checks. Run it on your own sessions before believing it about your own rules.

## Lessons

1. **Test the product, not the code.** Hundreds of passing tests did not show that the advice was useless.
   One experiment with real cases did.
2. **Most failures worth fixing are obedient ones.** In this archive the agent usually did what
   the file said. The file was wrong.
3. **Narrow the rule, do not add to it.** Every fix that worked changed a sentence that already existed,
   except the one where no rule existed.
4. **Always include a guard.** Deleting every approval rule would have scored well on the first table.
5. **Screen first.** Five cases never reproduced the problem. Without a baseline they would have counted as
   successes.
6. **A model needs to be asked about every case.** An open question lets it skip the hard ones quietly.
7. **Measure recall before setting a budget.** The default stop reads 54 of 168 groups because
   nothing was ever found after the 30th, not because 54 is a round number.
8. **Fakes must be good.** A capable agent inspects its tools. A weak stand-in measures the
   stand-in.
