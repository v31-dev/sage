---
name: sage-engine-review
description: "Use only when the user explicitly invokes sage-engine-review. Independently check Sage's core operation engine and its callers for deadlocks, races and consistency gaps over time (within Sage's convergence lag allowance), one area, tracker item, change or planned design at a time, or work out the areas from the code."
---

# Sage Engine Review

Run only when the user explicitly invokes this skill. A general review or validation request does not qualify.

Adversarial soundness review of Sage's operation engine: keep it **deadlock-free**, **race-free**, and **consistent over time** (within the ~1-minute lag allowance in [Core Context](../../../AGENTS.md#core-context-to-preserve)).

Deterministic structural checks are **already enforced by [test_engine_invariants.py](../../../app/tests/test_engine_invariants.py) in `pytest`**. Spend your reasoning budget on what static tests cannot prove: **concurrency, partial-failure, liveness, and state-consistency hazards**. Record findings only; fixes are separate user-approved changes.

Reference contract (verify against source and `engine_inventory.py`, never treat prose as proof):

- [docs/backend.md](../../../docs/backend.md#operation-queue) (`Operation Queue`, `Pause, Restore And Stop`, `Execution Modes, Pools And Logging`, `Pushed Updates`)
- [app/AGENTS.md](../../../app/AGENTS.md#operation-queue--scheduler) (`State & Resource Lifecycle`, `Operation Queue & Scheduler`, `Services, Locks & Updates`, `Code Layout`, `Async & task_id`)
- [AGENTS.md](../../../AGENTS.md#working-rules) (`Core Context To Preserve`, `Design And Ownership`)

## Scope

- **In:** the engine (`utils/queue.py`, `utils/executor.py`, `services/manager/queue.py`, `scheduler.py`, `Fact` in `services/updates.py`) and its boundary: enqueues, remote writes, shared memory writers, locks/offloads, decision tables and consumers, and what task bodies freeze, re-read, and settle.
- **Out:** speculative ideas, extra hardening without an integrity/liveness hazard, UI/payloads, doc/prose drift, resource lifecycle rules beyond locks/consistency, state placement and one-way data flow (`audit-codebase` covers them), and task wait times. Log out-of-scope observations in one line under `## Out of scope` without investigating.
- **Engineering posture:** follow [Core Context To Preserve](../../../AGENTS.md#core-context-to-preserve) — ~1-minute normal convergence and its three levels of how much a failure deserves: never (level 1), recover alone to a known, honest state (level 2), fail visibly (level 3). Judge machinery that serves only level 3 as a cost.

## Modes

The invocation names one mode. Each run is one mode in this session: **use no subagents,** and don't go on to another area after it.

- **`areas`:** work out the areas from the code and compare them with [areas.md](areas.md). No hazards are looked for.
- **An area** of `areas.md`: review it with Q1–Q3.
- **Another focus:** a tracker item, a change against a baseline revision or a planned design, reviewed the same way. If it is too big to read in full in one run, name the areas it touches and ask which to run instead.
- **Nothing named, or several areas:** review nothing. Show what `python3 -I .agents/skills/sage-engine-review/scripts/areas.py` prints (each area, when it was last reviewed, what changed in its files since, and files that no area names, which are a reason to run `areas`) and ask which to run: one of the areas, or `areas`. While there is no `areas.md`, offer only `areas`.

A whole-engine review is a run for each area, each in its own session.

## Before either

- **Memory:** initialize it via [AGENTS.md](../../../AGENTS.md#agent-memory) (global rules and memory index only).
- **Subject:** the working tree at the current commit. Record the full SHA and `git status --short` (a dirty tree is normal here; review it as it is). Read older versions with `git show <rev>:<path>`.
- **Run directory:** `<session scratchpad>/engine-review-<short-sha>-<YYYYMMDD>/` (append `-2` on same-day reruns). In the repos, write nothing but `areas.md`, as the modes below say.
- **Stay independent:** base everything on current source and evidence. Until the findings are final, don't open prior reviews, probes, todos or the backlog, except to prepare a tracker item below. Work in the current session whatever was discussed in it before, and say in the report if that included this focus.
- **Don't change this skill or its scripts during a run.** If an instruction is out of date or a script is wrong, say so in the hand-off, with what you saw and the smallest fix, for a separate session. If a script fails, do its check by hand and say that you did.
- **Inventory:** the call graph (`enqueues`, `effects`, `writers`), once `<run dir>/evidence/` exists:
  ```bash
  python3 -I .agents/skills/sage-engine-review/scripts/engine_inventory.py app > <run dir>/evidence/inventory.txt
  ```

## Areas

An area is what is written, with everything that writes it: Q1 can only be answered by who sees every writer of a resource.

1. Work the areas out from the inventory and the code, before opening `areas.md`. Group the work by the resource it changes. The engine itself (queue, lanes, scheduler, locks, `Fact`s, starting, pausing and stopping) is an area too. Work without a scope, such as an observation, goes with the state it updates.
2. Size each area so that one run can read all of its code: split what is too big, and join small ones that share most of theirs. Where a resource has too many writers for one area, split it by operation; each part still checks its writes against the others'.
3. Write `<run dir>/plan.md`: a `## <Area>` heading for each, with its scope, its files and the ids (`path:function`) of its inventory entries, each in one area. Check it with `areas.py --missing <run dir>/plan.md`.
4. **Without `areas.md`,** write it as below. **With it,** compare the two: work that only your plan has, an area that is too big or too small, two that overlap, a scope or file list that no longer fits. One that differs from yours but serves as well stays. Run `areas.py` on the existing file too: what it reports has to be among the changes. Propose the changes, each with its reason, and make them only after the user agrees. No change is a valid result.
5. Run `areas.py`, which has to report no problems, and reply with the areas, their scopes and the closest calls.

```
# Engine areas

### <Area>

_<Scope in one line: what it covers, and what a reader might look for in it that is in another area.>_
_Files: `app/<file>.py`, `app/<directory>/`._
_Last reviewed: never._
```

A scope names resources and operations, never scope strings, task names, findings or suspicions. The files are the area's own, those a change to which calls for another review; a file can be in two areas, and a directory stands for all in it. Together the areas name every file in `app/services/`, `app/routes/` and `app/templates/`, and any other in the inventory, each where a change to it matters; `areas.py` reports those that none names. A new heading starts at `never`, and an existing one keeps what it has.

## Review

1. **Prepare.** Tell the user the focus and the revision, and proceed without waiting.
   - **Area:** its scope decides what is in it.
   - **Tracker item:** look up only that item in `sage/todos/todo.md`, or else in `BACKLOG.md`, and read its detail file. Write a neutral `<run dir>/focus.md` naming the behaviour, affected resources and entry points, without prior findings, suspected causes or proposed fixes, and work from it. If the item is ambiguous or missing, ask.
   - **Planned design:** save it to `<run dir>/design.md`, distinguishing implemented behaviour, proposed behaviour and open questions. Leave open design choices open.
   - **Change:** extract the baseline (`git archive <rev> app | tar -x -C <run dir>/baseline`) and write its inventory to `<run dir>/evidence/inventory-baseline.txt` for comparison.
   - **Every focus:** run the full structural invariant suite. This doesn't widen the focus:
     ```bash
     (cd app && PYTHONDONTWRITEBYTECODE=1 .venv/bin/pytest --no-cov -p no:cacheprovider tests/test_engine_invariants.py)
     ```
2. **Read before analysing.** Read the reference docs above, then the focus's files whole, then every other writer of its resources that the inventory shows, with the callers, shared locks, admission, settlement and recovery they depend on. Batch it: many files in one call, in as few calls as show them uncut, since each further call reads the whole context again.
3. **Investigate Q1, Q2 and Q3** in turn. After each, write its candidates, verified paths, gaps and probes under `<run dir>/evidence/q<number>/`, so that they outlast a context compaction.
   - Read the source behind every inventory line you rely on (name resolution can over-approximate), and check what AST matching misses: explicit `.acquire()`/`.release()`, shared connection/pool error handling across sibling tasks, dynamic callbacks, and `asyncio.Lock` contention across awaits.
4. **Verify and merge.** Read the source behind every candidate again, now trying to disprove it: the guard, caller or recovery that makes it unreachable or harmless. Then follow what the questions share, including how work that outlives a scope affects later writers and recovery, and how blocked work affects settlement. Merge common causes, assign final grades and priorities, and carry unresolved gaps into `Not verified`.
5. **Record and hand off** as below. After an area's run that covered Q1–Q3, set its "Last reviewed" in `areas.md` to the subject's short SHA and today's date, as ``_Last reviewed: `<short sha>` (<YYYY-MM-DD>)._`` A run on another focus leaves it alone.

## Review Questions

Treat each as an **adversarial failure-mode investigation**: actively try to construct broken interleavings, partial failures, wedged states, and wait cycles against [app/AGENTS.md](../../../app/AGENTS.md#operation-queue--scheduler) and the live code/inventory.

### 1. Races on shared resources
- Group remote writes by **target resource** (including implicit side effects), not by function. Check every writer's scopes; any unscoped writer outside the three allowed categories in [Scope coverage](../../../app/AGENTS.md#operation-queue--scheduler) is a finding.
- **In-flight outliving scopes:** can a remote command or offloaded blocking call keep running after connection loss, timeout, or `CancelledError` releases its scope? Classify failure outcomes ("never started", "ended", "may still run"), trace multi-step retries and settled records, and check the worst/final effect against a subsequent writer.
- Verify pre-write containment/cleanup invariants hold unconditionally before the first mutating step across every writer of that resource.

### 2. Deadlocks & wait cycles
- Trace the wait graph across scopes, queue lock, `Fact` locks, service locks, `asyncio.Lock`s, executor lanes (e.g., a sync task blocking its own lane), the event loop, and SQLite.
- Verify no task body waits on another queued task, and inspect manual `.acquire()`/`.release()` or cross-service lock paths that static AST checks cannot see.

### 3. Consistency & liveness over time
- Trace **enqueue → start → result** for TOCTOU, staleness, and lost updates: frozen `inputs`, start-time re-reads/re-verifications, result authority (fingerprint/generation/revision), conflict policy for pending and running tasks (`DEDUP`, `REPLACE`, `REVISE`), concurrent direct route CRUD crossing an `await`, and shared in-memory state written without a common scope.
- Verify task-tracked rows (intents, queued markers) settle on every exit path (outcome, refusal, cancel, supersede, absorb, restore), that admission cancellation cannot drop unrelated or shared tasks, and that `Fact` baselines advance only after effects succeed.
- Check direct mutating routes for suspension points or external I/O between their admission/mode gate and DB commit where a concurrent restore could intervene.
- Verify unknown-state bounds on decision tables actually resolve for every waiting consumer (no permanently wedged state).

## Judge with evidence

- **Soundness-gated:** every finding must carry a reachable hazard that the table below ranks: data or committed state lost or corrupted, a target contradicting its record undetected, concurrent writers on one resource, or a deadlock or stuck Manager/consumer that does not recover by itself. Everything else goes in `## Out of scope`.
- **Clean pass is valid:** zero findings is a valid, expected outcome, and stretching low-probability interleavings to avoid an empty report is a review failure. It isn't proof of a sound engine either, since one run doesn't find everything: say what was covered.
- **No synthetic rule-gap hunting:** judge against real engine soundness — never manufacture findings solely to append new prose to `AGENTS.md` or `docs/`.
- **Real paths only:** a race needs a reachable interleaving through real entry points and guards (calling an internal writer directly shows mechanism only, not reproduction). A deadlock needs the complete wait cycle. Cite `file:line` for every finding and every specific invariant claim asserted.
- **Verify doubts in scratch space:** when source proof is uncertain, run probes against the real `TaskQueue`, `Fact`, or `next_to_start` with mocked task bodies in scratch space. Never contact live providers or write to the live DB. Run tests without polluting the tree:
  ```bash
  PYTHONDONTWRITEBYTECODE=1 .venv/bin/pytest --no-cov -p no:cacheprovider
  ```
- **Implementation grades:** `source-proven`, `reproduced` (via real entry points/guards), or `live-verified`.
- **Planned designs:** Review the proposal against current source on a best-effort basis. Apply implementation grades to existing defects. Grade hazards requiring proposed behaviour `design-inferred`, citing the proposal and relevant source. Assess reachability and priority assuming implementation as described. Put risks dependent on unresolved decisions in `Not verified`.
- **Priority** (independent of grade; group variants of one issue under its worst priority) follows [how much a failure deserves](../../../AGENTS.md#core-context-to-preserve) and what it takes to get there:

  | Outcome | Ordinary use | One fault or narrow race | Two or more together |
  | --- | --- | --- | --- |
  | **Level 1 harm:** data or committed state lost or corrupted, partial data treated as good, another Sage's resources touched, the Manager wedged | **P0** | **P1** | **P2** if a Manager deadlock or irreversible, else out of scope |
  | **No known, honest state:** stuck without a visible error, a false state or result that stays, or nothing the operator can do clears it | **P1** | **P2** | Out of scope |
  | **Recovers by itself** within ~5 minutes with nothing lost, **or fails visibly** | Out of scope | Out of scope | Out of scope |

  - *Ordinary use* includes scheduled jobs and normal concurrency. *One fault* is a Manager restart, a worker reboot, a brief connection drop, or a race such as a concurrent platform restore.
  - Level 1 harm includes what later work does with a bad state while it lasts. For one that recovers by itself, cite the mechanism.
  - A trigger not shown reachable through a real entry point and its guards is out of scope, whatever its outcome.

## Record and hand off

Save the run in its run directory. Change no runtime code, tests, or docs during the review.

- **Default to a single compact `README.md`** (beside `evidence/`) for up to 2 findings. With more, split them into `findings/NN-<slug>.md`.
- **`README.md`:** `# Engine review — <short-commit> (<YYYY-MM-DD>)`, subject paragraph (subject, full SHA, branch/tree state, focus, whether this session had discussed it before, paths covered, invariant/probe results), `## Findings` table (`# | Priority | Question | Finding | Grade`), brief `## 1.`–`## 3.` summaries (citing findings and key verified areas with `file:line`), `## Not verified`, `## Out of scope` (one line each), `## Other areas` (leads that belong to another area, areas that a change in shared code makes worth running again, and what didn't fit the areas; leave out when there are none), `## Tracker fit`, and `## Skill changes`.
- **Each finding (inline or in `findings/NN-<slug>.md`):** `# NN — <one-line claim>`, metadata (`Priority`, `Question`, `Grade`), then `## Locations`, `## Interleaving` (or `## Wait cycle`), `## Why the protection doesn't hold`, `## Impact`, `## Direction`, `## Test`, and `## Evidence and limits`.
  - **`## Impact`:** open with **Trigger:** (class and each independent required condition), **Damage:** (what is lost or contradicted, and whether downstream work can commit bad state during the window), and **Recovery:** (automatic mechanism with `file:line` and expected recovery time, or state whether recovery is manual, impossible, or unverified).
  - **`## Direction`:** treat as a **starting hypothesis**, not a binding spec — name the violated invariant and first what could be removed so the hazard disappears, list any new moving parts a patch would add (flags, locks, timers, markers, retries, states, static checks), and weigh three stances before recommending one: **patch** (cleanest structural fix), **simplify-upstream** (remove a concurrency path, cancellation point, or over-specified invariant so the hazard disappears), or **accept-risk** (the cure adds disproportionate machinery for a rare fault where visible failure + operator recovery is preferable). When 2+ findings cluster in the same mechanism, flag the cluster as a simplification signal rather than proposing separate defensive patches.
  - **`## Test`:** the regression test that would fail today and keep the hazard from coming back: a static invariant, a test with the real engine classes and a simulated worker, or a live test where Docker, systemd or the network decides. Say what it sets up and asserts, or why none is worth it.
- **Tracker cross-check (last, after findings are final):** read `sage/todos/todo.md`, its listed detail files, and `sage/todos/BACKLOG.md` in the memory repo. Fill `## Tracker fit` without altering any finding or writing to the tracker.
- **Hand-off:** reply with the README's path, its findings table and `## Other areas`, then ask which findings to promote. A promoted finding gets its full self-contained details, its `## Test` included, copied into its todo/backlog item, with no links back to the ephemeral report. For a rejected one, propose what in the rules, docs or code has to show why ([a rejection leaves no exception behind](../../../AGENTS.md#design-and-ownership)).

## Refine this skill

In a session of its own, never during a run.

New files, tasks and scopes need no edit here: the scripts read them from the code, and an `areas` run places them. These do:

- **An outside service that Sage writes to:** its class in `PROVIDERS`, the variables that hold it in `PROVIDER_VARIABLES` and its client library in `CLIENT_LIBS`, all in `engine_inventory.py`. Without them its calls are missing from `effects`.
- **A renamed or new way to queue or offload work:** `ENQUEUES`, `RESTORES` and `OFFLOADS` in `engine_inventory.py`.
- **A folder directly under `app/` whose code writes state or reaches a worker:** `OWNED` in `areas.py`. Without it, files there that the inventory doesn't list go unreported.
- **An engine file moved or added:** the paths under [Scope](#scope).

When a review reveals a recurring deterministic invariant gap, prefer adding a static check to [test_engine_invariants.py](../../../app/tests/test_engine_invariants.py) over growing `engine_inventory.py` or appending prose to `AGENTS.md`. A run proposes the smallest reusable skill or test fix under `## Skill changes`. Never hard-code task names, scope roots, counts, or past findings. Validate frontmatter, links, `test_engine_invariants.py`, `engine_inventory.py` and `areas.py` after any skill edit.
