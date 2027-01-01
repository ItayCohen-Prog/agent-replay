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

We first listed six real instruction problems by hand, then measured how many each setting found.

| Setting | Problems found | Tokens |
| --- | --- | --- |
| First version, one free-form answer per eight groups | 5 of 6 at best, one problem missed in 3 of 3 runs | not comparable |
| Final version, read everything, 5 runs | 6, 5, 6, 6, 6 | 138,000 to 141,000 each |
| Final version, default stop | 6 | 59,693 |

The first version did not fail because the model was weak. It was allowed to skip a case without
saying so. Asking for a verdict on every case, in smaller batches, with the strongest evidence
first, fixed that without a better model.

We also read 160 random replies that the filter had thrown away. None hid a new problem.

