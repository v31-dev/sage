---
name: sage-engine-review
description: Independently check Sage's core operation engine and the code that uses it for drift from its contract - that every piece of state lives where its kind says, that every task's scopes cover the resources it writes as the resource map lists them, that nothing can deadlock or race on those resources, and that the facts tasks and decisions read flow one way from their owners. Use when a change adds or alters a task, a scope, a remote write, a Fact, a lock or a decision table, when asked to evaluate the engine, or to check a planned design for it.
---

# Sage Engine Review

Keep the core scheduler engine intact as Sage grows: catch code that drifts from its contract, so the resources
tasks touch stay free of deadlocks and races and the facts they read flow one way. The contract is:

- operations.md's [Resources and scopes](../../../docs/operations.md#resources-and-scopes): the kinds of data and
  where each lives, every scope with the resource it holds and its writers, and the writers without a scope with what
  keeps them apart; and its [Admission](../../../docs/operations.md#admission);
- backend.md's [Execution Modes And Pools](../../../docs/backend.md#execution-modes-and-pools): the lanes, what each
  runs, and that a task holding a scope runs on `main`;
- app/AGENTS's [Operation Queue And Scheduler](../../../app/AGENTS.md#operation-queue-and-scheduler), [Services,
  Memory And Updates](../../../app/AGENTS.md#services-memory-and-updates), [Code
  Layout](../../../app/AGENTS.md#code-layout) and [Async And `task_id`](../../../app/AGENTS.md#async-and-task_id);
- the root's [working rules](../../../AGENTS.md#working-rules) 3 and 9–11.

This skill is how to check the code against the contract, and the contract against itself. It is a drift check, not
a design review: a finding names the line of the contract the code drifts from, or the gap in the contract the code
shows. A review records findings; fixing one is a separate change the user approves.

## Scope

- In: the engine (`utils/queue.py`, `utils/executor.py`, `services/manager/queue.py`, `scheduler.py`, `Fact` in
  `services/updates.py`) and its boundary: every enqueue, every remote write and the tasks that reach it, every reader
  of the queue, every Fact and lock, every decision table and its consumers, and what a task body freezes, re-reads
  and certifies.
- Out: anything that is not drift from the contract (an idea, extra hardening, a hypothetical, a simpler design),
  hunting bugs or auditing the rest of the code, the UI and payloads, docs drift beyond the contract and the queue
  docs below, a resource's lifecycle rules beyond its locks, how long a task waits, a lane's
  size, and scaling: a cost that shows only beyond the envelope in [Core
  Context](../../../AGENTS.md#core-context-to-preserve) is not a finding, and neither is a user's request a Manager
  restart drops before it started, which wrote nothing, with what that leaves standing (root working rule 10's
  accepted loss, left to the user); work that started is still checked for its resumption or recovery. Nor is a
  run of housekeeping, notification or telemetry work lost, delayed or repeated with nothing corrupted (Core
  Context's integrity line), nor a provider's reply lost after it acted, so that a re-sent call is refused (not
  designed for, app/AGENTS' retry line). Something out of scope met on the way gets
  one line in the hand-off, not an investigation.
- Say the subject (the engine, a change against its baseline commit, or a planned design) and the commit at the start.
  A planned design's open choices stay open.

## Ground it

- Initialize the memory repo through [root AGENTS](../../../AGENTS.md#agent-memory): read its global rules and
  memory index, skipping review and todo/backlog content until the tracker cross-check.
- Every run is independent. Do not read, search, reuse or cite prior reviews, their inventories or probes, or
  todo/backlog items before the findings are final. Do not use earlier review conclusions already in context as a
  checklist or evidence. Build the inventory, probes and findings afresh from the source being reviewed.
- Read the engine's files in full, the contract above, and the docs on the queue: backend.md's [Operation
  Queue](../../../docs/backend.md#operation-queue), [Pause And Stop](../../../docs/backend.md#pause-and-stop),
  [Execution Modes And Pools](../../../docs/backend.md#execution-modes-and-pools), [Choosing A Task
  Shape](../../../docs/backend.md#choosing-a-task-shape) and [Pushed Updates](../../../docs/backend.md#pushed-updates),
  and operations.md's [Resources and scopes](../../../docs/operations.md#resources-and-scopes),
  [Admission](../../../docs/operations.md#admission) and [Task catalog](../../../docs/operations.md#task-catalog).
  They are claims to check against the source, not proof.
- Inspect the working tree, staged and unstaged, without changing it; read an older version with
  `git show <rev>:<path>`.

## Build the inventory

From the repository root, `python3 -I .agents/skills/sage-engine-review/scripts/engine_inventory.py app` lists, from
the source:

- **enqueues:** each `add_task` with its key, name, scopes (what a variable in them holds), policy, lane, quiet flag,
  task body, params and inputs, and what it spreads from another value (`spread=`), and each call of a wrapper
  that enqueues the task it is given, with that call (a function that returns an `add_task`'s arguments as
  `dict(task=..., key=...)` for its callers to spread is one); with `writes=`, the commands its request function (and
  the wrapper) calls, which write rows around the `add_task`;
- **effects:** each remote call (SSH, Cloudflare, S3) by enclosing function, with every task body that reaches it
  through inline calls and that task's scopes and policy, or the root it is reached from when no task is;
- **writers:** each method of a service (a `Base` subclass) that writes its memory, whether it replaces an attribute
  whole (`=`) or changes it by item (`[]`) and whether it is async (the write can follow an await), with every task
  body that reaches it and that task's scopes and policy, or the root it is reached from when no task is;
- **locks:** each block that holds a lock or a database transaction and what it calls, marking a request, a Fact
  check or a publication, and a block of a class held across a call out of the manager (`!`, or `~` for an asyncio
  lock, which its other awaiters wait on but never blocks the loop);
- **readers:** what reads the queue and the params it reads, and each cancel with the queued tasks its scope can
  match, by the builders of their scopes: one with a scope per item has several subjects, and each shows the rows its
  request wrote;
- **facts:** each Fact, what its callback calls, and where Facts are checked;
- **decisions:** each decision in a `decisions.py` and its users, and each owner's raw fact compared in a workflow or
  a route: called on its owner, read off a value that holds it, a field of a record a service module defines, or a
  value a memory owner's call returned, followed through the locals it is assigned to.

Calls are resolved by name, so a list can name more than really reaches a line: read the source behind every line
before citing it, and complete what a name cannot show (a value passed in, a writer reached through a callback). For
a change, run it on the baseline too (`git archive <rev> app | tar -x -C <scratch dir>`) and compare.

Cross-check the candidate list against provider implementations and their route, startup, callback and thread
entry points: synchronous provider calls made inline can be absent, including an explicit test's effects. Inspect
explicit `.acquire()` / `.release()` paths too; the lock list covers context-manager blocks. Inside a provider class
its own API calls are not listed as remote; the lock list marks a block held across one, and a lock held so makes
every reader of that lock wait on the provider, the event loop included. Read the providers' connection handling too
(a pool, a shared connection, what an error path closes): one task's error that closes a shared connection ends the
commands of other tasks on it.

## Answer these, each with source locations

1. **Kinds and the map.** Each piece of state the code keeps lives where its kind says: configuration and accepted
   intent in the database, records on their target, observations in their owner's memory, history and telemetry in
   their stores. Each resource a task writes has its row in the map, with its scope, its builder and every writer the
   inventory finds; each writer outside the queue, a task writing an owner's memory its scopes don't cover included
   (the writers list), is in the writers without a scope, with what keeps it apart; every other row of the contract
   that names a writer or a table the subject touches (the model writer index, a shared hook's callers, the task
   catalog) still bears it out; each
   scope names a resource. Each task that holds a scope runs on `main`, and nothing relies on a lane's size to keep two
   tasks apart. Check both ways: a resource, writer or scope the code has and the map lacks, and a row the code no
   longer bears out. A row that declares an exception (a scope with no builder, a writer kept apart by something
   other than a scope, a task said to write nothing) is checked against the rule it departs from: an exception the
   rule does not allow is a gap.
2. **Races on the resources tasks touch.** For each remote write, the resource it changes (from its path or its
   owner's writer), side effects included (a Compose command creates and removes its project's networks and volumes),
   every task that reaches it and that task's scopes; group the writes by resource, not by command or function. On one
   lock path, each writer holds the resource's scope or an ancestor; under two roots, or two sibling scopes of one
   root, each writer holds both sides or only removes. A write no task
   reaches (a route, a callback, a thread) is a finding. Each scope is built by its resource's package; one built from
   a binding that can change is checked again at the task's start. A remote command can outlive the attempt that
   started it (a dropped connection leaves it running until its worker-side timeout): a retry of it, or the next task
   on its resource once the scope is released, is a second writer while it may still run. An offloaded blocking
   provider write (`run_in_executor_with_context`) inside a task named in another request's `cancels` is the same case:
   `CancelledError` unwinds the coroutine and releases its scopes immediately while the thread still runs. Sort each remote call's
   errors into "never started", "ended" and "may still run", say whether the code can tell them apart, and follow
   each to its retry and to the record it settles. For each retry inside a provider, name the request that starts the
   effect and whether a failure after it was sent, its reply lost, is retried as never started. Read the command or
   script such a call runs to its end: what it
   does last (a removal, a rename, a start) is the worst effect a second writer meets. Where a resource's rule has
   its writers stop what earlier work left running before they act (a containment stop), check that every writer
   the inventory lists for that resource runs it before its first write, and list each one that doesn't: a task that
   leaves no record when its command may still run relies on the next writer's stop.
3. **Deadlock.** The wait graph over scopes, the queue lock, Fact locks, service locks, lanes, the event loop and
   SQLite: for each lock, what runs under it and on which threads. Name the edges the engine makes impossible (the
   code) and those a rule forbids (the rule), and the call sites that keep or break each: a Fact callback that checks
   a Fact, an owner that enqueues or publishes under its lock, a sync task that waits on its own lane, a body that
   waits for another queued task.
4. **Consistency over time.** Enqueue, start, result: what a task freezes in `inputs`, what it reads again at its
   start, how its result is tied to what it applied (a fingerprint, a generation, its authority), and what guards it
   against writers outside the queue. Each reference a task carries in its key, params or inputs resolves at its start
   to the resource its scopes were built for: an id a deletion frees for reuse, or a row field another writer can
   change, is a binding to check again. Each DEDUP key has its periodic pass; a change that must be seen after a running
   task uses REPLACE. Order between tasks comes from scopes or from a body's follow-up request; nothing relies on when
   a task starts or on the order of tasks that do not conflict, and nothing starts a task ahead of earlier conflicting
   work. An owner's memory that tasks sharing no scope write (one replacing it whole with what it gathered across an
   await) is traced for lost updates against every writer of it the writers list shows, inline helpers in other tasks
   and routes included, not only its own repeats; a Fact callback is traced for the requests lost when it raises
   after `last` is set, and so is any baseline an owner moves before the effects keyed on its difference (a held
   snapshot the next one is compared with): whether an effect that fails after the move is seen again. A
   request function that writes rows before its `add_task` leaves a moment with neither; a body that reads the queue
   and then those rows is traced across it. A row a request writes for its task (an intent, a row recorded queued) is
   settled on every way that task can end: run to its outcome, refused, cancelled, superseded by a REVISE or REPLACE
   while waiting, absorbed by a DEDUP, or dropped by a restore. A way that leaves the row standing is traced to
   whatever reads it next. Each cancel, by key or by scope, is followed to every task it can remove, not only the ones
   its caller means: a task of several subjects goes with it, and a removed task's rows are settled by whoever removed
   it or not at all. Rows written around an admission are checked against a second request crossing the first between
   its writes and its `add_task`, or between its `add_task` and the settlement that follows: a settlement of others'
   rows covers exactly the tasks its admission superseded. Check every mutating route for what it waits on before its
   database write: a provider call there breaks the rule: the fact comes from its owner's observed memory, or the work
   goes to a task; and an await needs a check for a restore again right before the write; either can commit after a concurrent restore's install. A
   task that reads database rows before an `await` (provider I/O) and then writes a batch or plan built from them is
   traced across that `await` against concurrent direct route CRUD (no queue scope), which can delete or alter rows
   between the read and the commit.
5. **Data flow.** Each reader of the queue finds a subject by key and a resource by scope, never identity in params;
   the queue's facts only publish, and work is requested by a body's end, a state Fact's callback or a scheduled pass.
   For each decision table: its inputs with their owner, source and knowledge states, the bound on each state not
   known yet (root working rule 10), and its consumers. A bound is what turns the state known, traced to each consumer
   that waits on it, not only the headline; a repair that can fail is not a bound. A consumer that composes a decided
   question again from raw facts is a finding, and so is a workflow that decides a resource's status, refusal or
   correction inline from its owners' facts with no decision in the resource's package to call.

## Judge with evidence

- Each finding names the line of the contract it drifts from (a kind, a map row, an admission rule, an AGENTS rule),
  or the gap in the contract it shows. What names neither is not a finding.
- "By construction" names the code that makes a violation impossible; "by rule" names the AGENTS rule and whether the
  inventory shows every call site keeping it. Do not hold code to a rule the AGENTS files lack; a gap in the rules is
  itself a finding.
- A race needs the reachable interleaving and why the actual protection (scope, transaction, fingerprint,
  generation) does not stop it. Reachable means through an entry point the subject has (a route, startup, a scheduled
  job, a Fact callback, a body's follow-up request, a thread) and past its guards: the resource kinds, filters and
  preconditions it admits. A probe that calls a lower-level writer directly shows the mechanism, not the
  interleaving, and does not count as reproduced. A deadlock needs the whole wait cycle. Accepted lag is not a bug.
- A comparison with an outside design (a workqueue, a lock manager) is checked against its source or docs and
  linked.
- Settle a doubt on the real `TaskQueue`, `Fact` or `next_to_start` in the session's scratch space, task bodies
  mocked, extending the scenario suites' model where it helps; plant a violation to see what catches it. Never
  contact a live provider or write to the live database. Run the suites without writing into the tree:
  `PYTHONDONTWRITEBYTECODE=1 pytest --no-cov -p no:cacheprovider` from `app/`.
- Grade each finding: source-proven, reproduced or live-verified. A passing suite or a bounded review does not prove
  the absence of races.
- A finding needs an integrity outcome ([Core Context](../../../AGENTS.md#core-context-to-preserve)): data or
  committed state lost or corrupted, a target left contradicting its record, two writers on one resource, the
  Manager deadlocked or stuck until someone acts, or a gap in the rules that allows one. A run only lost, delayed,
  repeated or reported failed, with nothing corrupted (housekeeping, a notification, a failure a pass corrects, a
  stall that clears), is not a finding: one line in Out of scope.
- Give each finding a priority, apart from its grade, in this order: a trigger not shown reachable through an entry
  point is P3, whatever its outcome; otherwise P0 loses or corrupts data or committed state, or deadlocks the
  Manager; P1 leaves an integrity fault until someone acts (a second writer, a target contradicting its record, a
  row pointing at nothing, a refusal held for good, the Manager stuck); P2 is a P0 or P1 that needs a narrow window
  or that a pass corrects; P3 is a gap in the rules or an unguarded edge. A finding with several variants (a backup,
  a restore, a deploy) is one finding, with the priority of its worst variant.

## Record and hand off

- A run's report is ephemeral, so no later run can lean on it: save it in a new directory
  `engine-review-<short commit>-<YYYYMMDD>/` in the session's scratchpad directory (`/tmp` without one), never in the
  memory repo or the code repo (a second run on the same commit and day adds `-2`); a focus goes in the subject, not
  the name. Do not reconcile the report with earlier runs. The layout:

  ```text
  engine-review-<short commit>-<YYYYMMDD>/
    README.md              the report
    findings/NN-<slug>.md  one per finding, numbered from 01 in report order
    evidence/
      inventory.txt        the script's output (inventory-baseline.txt too, for a change)
      probes.py            the probes, one test_NN_<slug> per finding they settle
      probes.log           the probes' run
      suite.log            the suites' run
      planted.log          each planted violation and what caught it
  ```

- `README.md`: `# Engine review — <short commit> (<YYYY-MM-DD>)`, then a subject paragraph (the subject, full
  commit, branch and tree state, the focus, anything read beyond the source and why, and the suite and probe
  commands with their results). Then `## Findings`, a table `# | Priority | Question | Finding | Grade` linking each
  detail file; one section per question, `## 1. Kinds and the map`, `## 2. Races on the resources tasks touch`,
  `## 3. Deadlock`, `## 4. Consistency over time`, `## 5. Data flow`, each answered with source locations and citing findings by number, and
  what was checked and holds; then `## Not verified`, `## Out of scope` (one line each), `## Tracker fit` and
  `## Skill changes` (each "None" when none).
- A finding file: `# NN — <the claim in one line>`, then `Priority: P<n>. Question: <n. name>. Grade: <grade>
  (<how>).`, then `## Locations`, `## Interleaving` (or `## Wait cycle`), `## Why the protection doesn't hold`,
  `## Contract` (the line it drifts from, or the gap), `## Direction` and `## Evidence and limits`, which names the `evidence/` file and test that shows it and
  what it does not show. A direction prefers, in order: reading what an owner already observes, when its lag stays
  within [Core Context](../../../AGENTS.md#core-context-to-preserve)'s allowance; the resource's existing pattern;
  then new machinery. Probe code lives in `probes.py`, not in a finding; a few quoted lines are fine.
- `evidence/` holds only files the run produced and leaves out one with nothing in it. `probes.py` runs from an
  extracted copy of `app/` in scratch space, with its command in its docstring.
- Report by the five questions, the map first, then races and deadlocks, then what was not verified.
- Change no runtime code, test or doc during the review.
- Cross-check the tracker last, once every finding is final: in the memory repo, read `sage/todos/todo.md` (open and
  done items) with the detail files of the items it lists, and `sage/todos/BACKLOG.md`. In `## Tracker fit`, for each finding, name the
  item it fits, in one line with why: the same defect, an item whose planned change would settle or change it, or a
  done item it contradicts (a regression). A finding that fits none is listed as new. The cross-check changes no
  finding, its priority or its grade, and writes nothing into the tracker.
- A finding the user promotes to a todo, sprint or backlog item is written into that item whole, so it stands alone
  once the report is gone: its locations, the interleaving or wait cycle, why the protection doesn't hold, the contract,
  the direction, and what the evidence showed and did not show (a probe as the scenario it ran). The item links
  nothing in the report.

## Refine this skill

- When a review shows a blind spot, a false positive or an unclear step, propose the smallest reusable fix in the
  procedure or the script under `## Skill changes`; it is made only on the user's go-ahead, after the review. A rule
  goes to the AGENTS file that owns it, with the user's approval. Hard-code no task names, scope roots, counts or
  answers to past findings.
- Validate the frontmatter and links, run the script, and report what changed and why.
