---
name: sage-engine-review
description: Independently check Sage's core operation engine and its callers for deadlocks, races, consistency gaps over time (within Sage's convergence lag allowance), and broken one-way data flow. Use when a change adds or alters a task, scope, remote write, Fact, lock, or decision table, when evaluating the engine, or when reviewing a planned engine design.
---

# Sage Engine Review

Adversarial soundness review of Sage's operation engine: keep it **deadlock-free**, **race-free**, and **consistent over time** (within the ~1-minute lag allowance in [Core Context](../../../AGENTS.md#core-context-to-preserve)), with **one-way data flow** from fact owners through pure decisions to workflows.

Deterministic structural checks are **already enforced by [test_engine_invariants.py](../../../app/tests/test_engine_invariants.py) in `pytest`**. Spend your reasoning budget on what static tests cannot prove: **P0–P2 concurrency, partial-failure, liveness, and state-consistency hazards**. Treat map/boundary hygiene (**P3**) as a lightweight secondary pass. Record findings only; fixes are separate user-approved changes.

Reference contract (treat docs as claims to verify against source, not proof):

- [docs/operations.md](../../../docs/operations.md#resources-and-scopes) (`Resources and scopes`, `Writers without a scope`, `Admission`, `Task catalog`)
- [docs/backend.md](../../../docs/backend.md#operation-queue) (`Operation Queue`, `Pause And Stop`, `Execution Modes And Pools`, `Choosing A Task Shape`, `Pushed Updates`)
- [app/AGENTS.md](../../../app/AGENTS.md#operation-queue--scheduler) (`State & Resource Lifecycle`, `Operation Queue & Scheduler`, `Services, Locks & Updates`, `Code Layout`, `Async & task_id`)
- [AGENTS.md](../../../AGENTS.md#working-rules) (`Core Context To Preserve`, `Design And Ownership`)

## Scope

- **In:** the engine (`utils/queue.py`, `utils/executor.py`, `services/manager/queue.py`, `scheduler.py`, `Fact` in `services/updates.py`) and its boundary: enqueues, remote writes, shared memory writers, locks/offloads, decision tables and consumers, and what task bodies freeze, re-read, and settle.
- **Out:** speculative ideas, extra hardening without an integrity/liveness hazard, UI/payloads, resource lifecycle rules beyond locks/consistency, and task wait times. Log out-of-scope observations in one line under `## Out of scope` without investigating.
- **Settled non-goals** (out of scope when a finding rests only on one of these):
  - Scale beyond [Core Context](../../../AGENTS.md#core-context-to-preserve) or lag within its convergence allowance.
  - Unstarted queued user requests dropped on restart ([State & Resource Lifecycle](../../../app/AGENTS.md#state--resource-lifecycle)); started work is still checked.
  - Best-effort housekeeping, notifications, and telemetry lost, delayed, or repeated without corruption ([Core Context](../../../AGENTS.md#core-context-to-preserve)).
  - Single-call provider retries after a lost reply ([Database & Commands](../../../app/AGENTS.md#database--commands)); multi-step/batch retries losing completed steps are still checked.
  - Declared exceptions in [Writers without a scope](../../../docs/operations.md#writers-without-a-scope) within their stated bound (verify the bound itself).
- State the subject (whole engine, change vs. baseline commit, or planned design) and commit SHA upfront. Leave a planned design's open choices open.

## Run the review

Run change reviews and planned designs inline. For an explicitly requested whole-engine review, use the following split when delegation is authorized and available. Otherwise cover all four questions inline.

1. **Parent prepares once.** Create the run directory described in Record and hand off, establish the subject and tree state, and complete Ground it. Share the inventory read-only.
2. **Investigate in parallel.** Start one independent subagent per question (Q1, Q2, Q3). Give each only this assignment with the values filled in:
   > Follow `.agents/skills/sage-engine-review/SKILL.md` as the investigator for Q<number> across the whole working tree at <full SHA>. Read the engine and references in full. Use <run dir>/evidence/inventory.txt. The parent ran the suite and inventory. Apply Scope, Ground it and Judge with evidence to your question only. Write only under <run dir>/evidence/q<number>/, including any probes. Return the path to your notes covering candidate findings with cited evidence and limits, verified paths, coverage gaps and leads for other questions. Do not delegate, read other investigations, consult the tracker or write the final report.
3. **Parent verifies and integrates.** Complete Q4 and take over any unfinished investigation inline. Re-read the source behind every candidate and test its reachability and impact. Follow leads across questions, including how work that outlives a scope affects later writers and recovery, and how blocked work affects settlement. Merge common causes, assign final grades and priorities, and carry unresolved gaps into `Not verified`. Only the parent performs Record and hand off, including the final tracker cross-check.

## Ground it

- Initialize the memory repo via [AGENTS.md](../../../AGENTS.md#agent-memory) (read global rules and memory index only — skip todos, backlog, and prior reviews until the final tracker cross-check).
- **Every run is independent.** Never read, reuse, or cite prior reviews, probes, or todo items before findings are final.
- Read the engine files in full plus the reference docs above, and inspect the working tree without modifying it (read older versions with `git show <rev>:<path>`).
- Run the structural invariant suite first and write the call-graph inventory (`enqueues`, `effects`, `writers`) to scratch rather than dumping it to stdout (for change-scoped reviews, filter by target resource/module):
  ```bash
  (cd app && PYTHONDONTWRITEBYTECODE=1 .venv/bin/pytest --no-cov -p no:cacheprovider tests/test_engine_invariants.py)
  python3 -I .agents/skills/sage-engine-review/scripts/engine_inventory.py app > <scratch>/evidence/inventory.txt
  ```
- Read the source behind every cited line (name resolution can over-approximate), and manually check what AST matching misses: explicit `.acquire()`/`.release()`, shared connection/pool error handling across sibling tasks, dynamic callbacks, and `asyncio.Lock` contention across awaits.
- For a change review, extract the baseline to scratch (`git archive <rev> app | tar -x -C <scratch>`) and compare inventories.

## Review Questions

Treat Questions 1–3 as **adversarial failure-mode investigations** — actively try to construct broken interleavings, partial failures, wedged states, and wait cycles against [app/AGENTS.md](../../../app/AGENTS.md#operation-queue--scheduler) and [docs/operations.md](../../../docs/operations.md#resources-and-scopes). Keep Question 4 brief (**P3 at most**).

### 1. Races on shared resources (P0–P2)
- Group remote writes by **target resource** (including implicit side effects), not by function. Check every writer's scopes; unscoped writes to Sage-managed state outside [Writers without a scope](../../../docs/operations.md#writers-without-a-scope) and startup bootstrap are findings.
- **In-flight outliving scopes:** can a remote command or offloaded blocking call keep running after connection loss, timeout, or `CancelledError` releases its scope? Classify failure outcomes ("never started", "ended", "may still run"), trace multi-step retries and settled records, and check the worst/final effect against a subsequent writer.
- Verify pre-write containment/cleanup invariants hold unconditionally before the first mutating step across every writer of that resource.

### 2. Deadlocks & wait cycles (P0–P2)
- Trace the wait graph across scopes, queue lock, `Fact` locks, service locks, `asyncio.Lock`s, executor lanes (e.g., a sync task blocking its own lane), the event loop, and SQLite.
- Verify no task body waits on another queued task, and inspect manual `.acquire()`/`.release()` or cross-service lock paths that static AST checks cannot see.

### 3. Consistency & liveness over time (P0–P2)
- Trace **enqueue → start → result** for TOCTOU, staleness, and lost updates: frozen `inputs`, start-time re-reads/re-verifications, result authority (fingerprint/generation/revision), conflict policy for pending and running tasks (`DEDUP`, `REPLACE`, `REVISE`), concurrent direct route CRUD crossing an `await`, and shared in-memory state written without a common scope.
- Verify task-tracked rows (intents, queued markers) settle on every exit path (outcome, refusal, cancel, supersede, absorb, restore), that admission cancellation cannot drop unrelated or shared tasks, and that `Fact` baselines advance only after effects succeed.
- Check direct mutating routes for suspension points or external I/O between their admission/mode gate and DB commit where a concurrent restore could intervene.
- Verify unknown-state bounds on decision tables actually resolve for every waiting consumer (no permanently wedged state).

### 4. Map & data-flow hygiene (lightweight pass — P3 at most)
- Spot-check state placement ([State & Resource Lifecycle](../../../app/AGENTS.md#state--resource-lifecycle)) and flag genuine inaccuracies in [Resources and scopes](../../../docs/operations.md#resources-and-scopes) or [Operation Queue](../../../docs/backend.md#operation-queue) examples that would mislead callers.
- Flag workflows or routes that override a decision's output or recompose a decided question from raw facts instead of calling `decisions.py`.

## Judge with evidence

- **Soundness-gated:** every finding must carry either an integrity/concurrency/liveness hazard (**P0–P2**: data/committed state lost or corrupted, target contradicting its record, concurrent writers on one resource, deadlock or stuck Manager/consumer) or a boundary/accuracy issue (**P3**: unreachable trigger, broken one-way data-flow boundary without corruption, or misleading resource-map/doc inaccuracy). A run merely lost, delayed, repeated, or reported failed with nothing corrupted goes in `## Out of scope`.
- **No synthetic rule-gap hunting:** judge against real engine soundness and [docs/operations.md](../../../docs/operations.md#resources-and-scopes) — never manufacture findings solely to append new prose to `AGENTS.md`.
- **Real paths only:** a race needs a reachable interleaving through real entry points and guards (calling an internal writer directly shows mechanism only, not reproduction). A deadlock needs the complete wait cycle. Cite `file:line` for every finding and every specific invariant claim asserted.
- **Verify doubts in scratch space:** when source proof is uncertain, run probes against the real `TaskQueue`, `Fact`, or `next_to_start` with mocked task bodies in scratch space. Never contact live providers or write to the live DB. Run tests without polluting the tree:
  ```bash
  PYTHONDONTWRITEBYTECODE=1 .venv/bin/pytest --no-cov -p no:cacheprovider
  ```
- **Grades:** `source-proven`, `reproduced` (via real entry points/guards), or `live-verified`.
- **Priority decision order** (independent of grade; group variants of one issue under its worst priority; apply top-to-bottom):
  1. Trigger not shown reachable via a real entry point and its guards → **P3** (regardless of outcome).
  2. Broken data-flow boundary with no corruption, or misleading resource-map/doc inaccuracy → **P3**.
  3. Reachable Manager deadlock under normal concurrency, or lasting data/committed-state loss or corruption without requiring an uncommon timing coincidence → **P0**.
  4. Reachable integrity/liveness hazard requiring an uncommon timing coincidence (narrow race window such as concurrent platform restore, shutdown mid-step, or lost reply), or self-repaired by a periodic pass within its cadence → **P2**.
  5. Otherwise, a reachable integrity/liveness fault persisting until manual intervention (concurrent writers, target contradicting record, dangling ref, permanent refusal, wedged Manager/consumer) → **P1**.

## Record and hand off

Save each run ephemerally in `<scratch>/engine-review-<short-commit>-<YYYYMMDD>/` (never in the code or memory repo; append `-2` on same-day reruns). Change no runtime code, tests, or docs during the review.

- **Default to a single compact `README.md`** (with `evidence/inventory*.txt`, plus `evidence/probes.py`/logs only when run) for change-scoped or small reviews (0–2 findings). Split into `findings/NN-<slug>.md` only for larger whole-engine audits (3+ findings).
- **`README.md`:** `# Engine review — <short-commit> (<YYYY-MM-DD>)`, subject paragraph (subject, full SHA, branch/tree state, focus, invariant/probe results), `## Findings` table (`# | Priority | Question | Finding | Grade`), brief `## 1.`–`## 4.` summaries (citing findings and key verified areas with `file:line`), `## Not verified`, `## Out of scope` (one line each), `## Tracker fit`, and `## Skill changes`.
- **Each finding (inline or in `findings/NN-<slug>.md`):** `# NN — <one-line claim>`, metadata (`Priority`, `Question`, `Grade`), then `## Locations`, `## Interleaving` (or `## Wait cycle`), `## Why the protection doesn't hold`, `## Impact`, `## Direction`, and `## Evidence and limits`.
  - **`## Direction`:** treat as a **starting hypothesis**, not a binding spec — name the violated invariant, reason from first principles, and compare the cleanest structural fix against simplifying an over-specified invariant or accepting a bounded non-goal.
- **Tracker cross-check (last, after findings are final):** read `sage/todos/todo.md`, its listed detail files, and `sage/todos/BACKLOG.md` in the memory repo. Fill `## Tracker fit` without altering any finding or writing to the tracker.
- If the user later promotes a finding to a todo/backlog item, copy its full self-contained details into that item with no links back to the ephemeral report.

## Refine this skill

When a review reveals a recurring deterministic invariant gap, prefer adding a static check to [test_engine_invariants.py](../../../app/tests/test_engine_invariants.py) over growing `engine_inventory.py` or appending prose to `AGENTS.md`. Propose the smallest reusable skill or test fix under `## Skill changes` (applied only after user approval). Never hard-code task names, scope roots, counts, or past findings. Validate frontmatter, links, `test_engine_invariants.py`, and `engine_inventory.py` after any skill edit.
