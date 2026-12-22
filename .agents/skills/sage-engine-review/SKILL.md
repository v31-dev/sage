---
name: sage-engine-review
description: "Use only when the user explicitly invokes sage-engine-review. Independently check Sage's core operation engine and its callers for deadlocks, races, consistency gaps over time (within Sage's convergence lag allowance), and broken one-way data flow, across the whole engine or focused on a tracker item, engine area, change or planned design."
---

# Sage Engine Review

Run only when the user explicitly invokes this skill. A general review or validation request does not qualify.

Adversarial soundness review of Sage's operation engine: keep it **deadlock-free**, **race-free**, and **consistent over time** (within the ~1-minute lag allowance in [Core Context](../../../AGENTS.md#core-context-to-preserve)), with **one-way data flow** from fact owners through pure decisions to workflows.

Deterministic structural checks are **already enforced by [test_engine_invariants.py](../../../app/tests/test_engine_invariants.py) in `pytest`**. Spend your reasoning budget on what static tests cannot prove: **P0–P2 concurrency, partial-failure, liveness, and state-consistency hazards**. Treat map/boundary hygiene (**P3**) as a lightweight secondary pass. Record findings only; fixes are separate user-approved changes.

Reference contract (verify against source and `engine_inventory.py`, never treat prose as proof):

- [docs/backend.md](../../../docs/backend.md#operation-queue) (`Operation Queue`, `Pause, Restore And Stop`, `Execution Modes, Pools And Logging`, `Pushed Updates`)
- [app/AGENTS.md](../../../app/AGENTS.md#operation-queue--scheduler) (`State & Resource Lifecycle`, `Operation Queue & Scheduler`, `Services, Locks & Updates`, `Code Layout`, `Async & task_id`)
- [AGENTS.md](../../../AGENTS.md#working-rules) (`Core Context To Preserve`, `Design And Ownership`)

## Scope

- **In:** the engine (`utils/queue.py`, `utils/executor.py`, `services/manager/queue.py`, `scheduler.py`, `Fact` in `services/updates.py`) and its boundary: enqueues, remote writes, shared memory writers, locks/offloads, decision tables and consumers, and what task bodies freeze, re-read, and settle.
- **Out:** speculative ideas, extra hardening without an integrity/liveness hazard, UI/payloads, doc/prose drift, resource lifecycle rules beyond locks/consistency, and task wait times. Log out-of-scope observations in one line under `## Out of scope` without investigating.
- **Engineering posture:** follow [Core Context To Preserve](../../../AGENTS.md#core-context-to-preserve) — ~1-minute normal convergence and its three levels of how much a failure deserves: never (level 1), recover alone to a known, honest state (level 2), fail visibly (level 3). Judge machinery that serves only level 3 as a cost.
- **Settled non-goals** (out of scope when a finding rests only on one of these):
  - A container left stopped with a clear error and a notice, work that must be asked again, repeated work, or brief downtime, when no level 1 harm follows.
  - Normal convergence lag within [Core Context](../../../AGENTS.md#core-context-to-preserve) (~1 minute) where existing periodic passes converge without corrupting committed state.
  - Unstarted queued user requests dropped on restart ([State & Resource Lifecycle](../../../app/AGENTS.md#state--resource-lifecycle)); started work is still checked.
  - Best-effort housekeeping, notifications, and telemetry lost, delayed, or repeated without corruption ([Core Context](../../../AGENTS.md#core-context-to-preserve)).
  - Single-call provider retries after a lost reply ([Database & Commands](../../../app/AGENTS.md#database--commands)); multi-step/batch retries losing completed steps are still checked.
  - Stacked coincidences (two or more independent faults or improbable timings together) unless they cause a Manager deadlock or irreversible loss or corruption of data or committed state.
  - Missing or outdated prose narration of code internals in `docs/`.

## Inputs

Resolve execution and focus independently. Both modes cover Q1–Q4 with the same evidence, verification and reporting requirements.

- **Execution:** explicitly invoking this skill requests subagents by default. Run all four investigations sequentially in this session if the user says “inline”, “without subagents” or equivalent, or if the client lacks subagents.
- **Session context:** classify the parent session at invocation as fresh, existing or unknown using available conversation history. Briefly name relevant earlier topics or state that none were discussed if known. If history is insufficient, use unknown without asking for confirmation.
- **Subject:** the working tree at the current commit. Record the full SHA and `git status --short` (a dirty tree is normal here; review it as it is).
- **Focus:** default to the whole engine and its boundary. Prefer focused reviews scoped to a change or area during a PR, and at most one whole-engine review per milestone (triaging clusters of findings in one mechanism as simplification work rather than running back-to-back whole-engine sweeps on patches). If the user names a tracker item, an engine area, a change against a baseline revision or a planned design, review only that focus and its dependencies. Follow relevant callers, competing writers, shared locks, admission, settlement and recovery across file boundaries. Leave open design choices open.
- **Run directory:** `<session scratchpad>/engine-review-<short-sha>-<YYYYMMDD>/` (append `-2` on same-day reruns). Never write in the code or memory repo.

## Phases

1. **Prepare** (this session): record the subject, session context, execution mode and focus. Initialize memory and run the parent checks in Ground it. Save a conversation-only design to `<run dir>/design.md`.
   - For a tracker item, only the parent may look up the requested item in `sage/todos/todo.md` and read its detail file. For a backlog item or if the index has no match, the parent may consult `sage/todos/BACKLOG.md`. If the item is ambiguous or missing, ask for clarification before investigating.
   - For an engine area, ask for clarification only if its boundaries are ambiguous.
   - For a tracker item or engine area, write a neutral `<run dir>/focus.md` naming the behaviour, affected resources and entry points. Default to current behaviour and exclude proposed fixes. If the user requests a proposed or planned design, label the brief as a planned design and include the supplied proposal, distinguishing implemented behaviour, remaining proposed behaviour and open questions. Exclude prior findings and suspected causes outside the proposal. Use this brief as the scope in either mode.
   - Before investigating, tell the user the session context, actual execution mode, resolved focus and working tree revision. Proceed without waiting for confirmation.
2. **Investigate** (one investigation per question, Q1–Q4): in subagent mode, launch one general-purpose agent per question in parallel up to client capacity, starting remaining agents as slots free up. Each agent must be able to run shell commands and write files in its own evidence directory. Follow the global rules for model and effort. Give each agent a fresh context with only the filled-in prompt below. Inline, perform the same assignments in order. Save cross-question analysis for verification. Write each question's notes and probes under `<run dir>/evidence/q<number>/`, including during inline fallback. If delegation fails or an investigation returns incomplete coverage, complete the outstanding investigation inline and disclose the fallback in the report.
   > Follow `.agents/skills/sage-engine-review/SKILL.md` as the investigator for Q<number> at commit `<full sha>`, focus
   > `<whole engine | tracker item or engine area in <run dir>/focus.md | change from <rev> | planned design in <run dir>/focus.md or <run dir>/design.md>`. The parent ran the suite and inventory into
   > `<run dir>/evidence/`. Apply Scope, Ground it and Judge with evidence to your question only. Write only under
   > `<run dir>/evidence/q<number>/`, including any probes. Reply with the path to your notes covering candidate
   > findings with cited evidence and limits, verified paths, coverage gaps and leads for other questions. Do not
   > delegate, read other investigations, consult the tracker or write the final report.
3. **Verify and merge** (this session, after all four investigations): re-read the source behind every candidate and test its reachability and impact. Keep investigation, verification and reporting within the selected focus. Follow cross-question leads only where they affect that focus, including how work that outlives a scope affects later writers and recovery, and how blocked work affects settlement. Merge common causes, assign final grades and priorities, and carry unresolved gaps into `Not verified`. Then Record and hand off, including the final tracker cross-check.

## Ground it

- Initialize memory via [AGENTS.md](../../../AGENTS.md#agent-memory) (global rules and memory index only).
- **Independence is best-effort.** Base findings on current source and evidence. Until findings are final, do not consult prior reviews, probes, todos or backlog except for the parent's tracker-item preparation above. Investigators use the neutral brief and never consult the tracker directly. The user accepts that prior conversation and tracker preparation may introduce bias, especially in inline reviews. Proceed in the current session without requiring a fresh session or confirmation.
- Read the reference docs above. For whole-engine reviews read the engine files in full. For focused reviews, start from `<run dir>/focus.md`, the diff against the baseline or the supplied design. Use the inventory to trace dependencies and read only the relevant paths. Inspect the working tree without modifying it (read older versions with `git show <rev>:<path>`).
- **Parent only, every focus:** run the full structural invariant suite and write the full call-graph inventory (`enqueues`, `effects`, `writers`) to the run directory. These checks do not expand a focused investigation:
  ```bash
  (cd app && PYTHONDONTWRITEBYTECODE=1 .venv/bin/pytest --no-cov -p no:cacheprovider tests/test_engine_invariants.py)
  python3 -I .agents/skills/sage-engine-review/scripts/engine_inventory.py app > <run dir>/evidence/inventory.txt
  ```
  For a change focus, also extract the baseline (`git archive <rev> app | tar -x -C <run dir>/baseline`) and write its inventory to `<run dir>/evidence/inventory-baseline.txt` for comparison.
- Read the source behind every cited line (name resolution can over-approximate), and manually check what AST matching misses: explicit `.acquire()`/`.release()`, shared connection/pool error handling across sibling tasks, dynamic callbacks, and `asyncio.Lock` contention across awaits.

## Review Questions

Treat Questions 1–3 as **adversarial failure-mode investigations** — actively try to construct broken interleavings, partial failures, wedged states, and wait cycles against [app/AGENTS.md](../../../app/AGENTS.md#operation-queue--scheduler) and the live code/inventory. Keep Question 4 brief (**P3 at most**).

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

### 4. Data-flow hygiene (lightweight pass — P3 at most)
- Spot-check state placement ([State & Resource Lifecycle](../../../app/AGENTS.md#state--resource-lifecycle)).
- Flag workflows or routes that override a decision's output or recompose a decided question from raw facts instead of calling `decisions.py`.

## Judge with evidence

- **Soundness-gated:** every finding must carry either an integrity/concurrency/liveness hazard (**P0–P2**: data/committed state lost or corrupted, target contradicting its record undetected, concurrent writers on one resource, deadlock or stuck Manager/consumer that does not self-recover) or a **P3** issue (unreachable trigger, broken one-way data-flow boundary without corruption, or a normal-path transient issue). A run merely lost, delayed, repeated, or reported failed with nothing corrupted, or a stacked coincidence without a Manager deadlock or irreversible loss or corruption of data or committed state, goes in `## Out of scope`.
- **Clean pass is valid:** zero findings is a valid, expected outcome on a sound engine. Stretching low-probability interleavings to avoid an empty report is a review failure.
- **No synthetic rule-gap hunting:** judge against real engine soundness — never manufacture findings solely to append new prose to `AGENTS.md` or `docs/`.
- **Real paths only:** a race needs a reachable interleaving through real entry points and guards (calling an internal writer directly shows mechanism only, not reproduction). A deadlock needs the complete wait cycle. Cite `file:line` for every finding and every specific invariant claim asserted.
- **Verify doubts in scratch space:** when source proof is uncertain, run probes against the real `TaskQueue`, `Fact`, or `next_to_start` with mocked task bodies in scratch space. Never contact live providers or write to the live DB. Run tests without polluting the tree:
  ```bash
  PYTHONDONTWRITEBYTECODE=1 .venv/bin/pytest --no-cov -p no:cacheprovider
  ```
- **Implementation grades:** `source-proven`, `reproduced` (via real entry points/guards), or `live-verified`.
- **Planned designs:** Review the proposal against current source on a best-effort basis. Apply implementation grades to existing defects. Grade hazards requiring proposed behaviour `design-inferred`, citing the proposal and relevant source. Assess reachability and priority assuming implementation as described. Put risks dependent on unresolved decisions in `Not verified`.
- **Priority decision order** (independent of grade; group variants of one issue under its worst priority; apply top-to-bottom):
  1. Trigger not shown reachable via a real entry point and its guards → **P3** (regardless of outcome).
  2. Broken data-flow boundary with no corruption → **P3**.
  3. Otherwise, classify a reachable integrity/liveness hazard by **Severity × Trigger**:
     - **Severity** (first match wins)
       1. *Lasting* — level 1 harm: Manager deadlock, loss or corruption of data or committed state, partial data treated as good, or another Sage's resources touched, including through downstream operations acting on transient bad state. For *stacked* triggers, only hazards that cannot be undone by Retry, Resync, or Discover (a Manager deadlock or irreversible loss/corruption of data or committed state) are in scope.
       2. *Transient* — no data or committed state can be lost or corrupted, nothing can commit bad state during the window, and an existing automatic self-recovery mechanism repairs the fault within a ~5-minute cap under normal conditions without recurring each cycle. Cite the mechanism and expected recovery time in `## Impact`.
       3. *Persistent* — any remaining hazard that stays wedged with no visible error, shows something false as true, or that no operator action clears.
     - **Trigger:** *normal* (ordinary use, scheduled jobs, normal concurrency) · *uncommon* (one level 2 fault, a Manager restart, worker reboot or brief connection drop, or one narrow race such as a concurrent platform restore) · *stacked* (two or more independent improbable coincidences enumerate each independent condition).

     | Severity \ Trigger | normal | uncommon (one fault or race) | stacked (2+ coincidences) |
     | --- | --- | --- | --- |
     | **lasting** | **P0** | **P1** | **Out of scope** *(P2 only if Manager deadlock or irreversible loss or corruption of data or committed state)* |
     | **persistent** | **P1** | **P2** | **Out of scope** |
     | **transient** | **P3** | **Out of scope** | **Out of scope** |

## Record and hand off

Save the run in its run directory. Change no runtime code, tests, or docs during the review.

- **Default to a single compact `README.md`** (beside `evidence/`) for focused or small reviews (0–2 findings). Split into `findings/NN-<slug>.md` only for larger whole-engine audits (3+ findings).
- **`README.md`:** `# Engine review — <short-commit> (<YYYY-MM-DD>)`, subject paragraph (subject, full SHA, branch/tree state, session context, actual execution mode, focus, paths covered, invariant/probe results), `## Findings` table (`# | Priority | Question | Finding | Grade`), brief `## 1.`–`## 4.` summaries (citing findings and key verified areas with `file:line`), `## Not verified`, `## Out of scope` (one line each), `## Tracker fit`, and `## Skill changes`.
- **Each finding (inline or in `findings/NN-<slug>.md`):** `# NN — <one-line claim>`, metadata (`Priority`, `Question`, `Grade`), then `## Locations`, `## Interleaving` (or `## Wait cycle`), `## Why the protection doesn't hold`, `## Impact`, `## Direction`, and `## Evidence and limits`.
  - **`## Impact`:** open with **Trigger:** (class and each independent required condition), **Damage:** (what is lost or contradicted, and whether downstream work can commit bad state during the window), and **Recovery:** (automatic mechanism with `file:line` and expected recovery time, or state whether recovery is manual, impossible, or unverified). For reachable P3s, explicitly note **Below the practical soundness gate** and why.
  - **`## Direction`:** treat as a **starting hypothesis**, not a binding spec — name the violated invariant and first what could be removed so the hazard disappears, list any new moving parts a patch would add (flags, locks, timers, markers, retries, states, static checks), and weigh three stances before recommending one: **patch** (cleanest structural fix), **simplify-upstream** (remove a concurrency path, cancellation point, or over-specified invariant so the hazard disappears), or **accept-risk** (the cure adds disproportionate machinery for a rare fault where visible failure + operator recovery is preferable). When 2+ findings cluster in the same mechanism, flag the cluster as a simplification signal rather than proposing separate defensive patches.
- **Scenario cross-check (after findings are final):** look up each finding's scenario in [docs/scenarios.md](../../../docs/scenarios.md). Move one whose outcome is described there and carries no ⚠️ to `## Out of scope`, unless it does level 1 harm: that outcome is intended. Name the entry in the others, with its ⚠️ if it has one, and say so when none covers it. Don't edit that file.
- **Tracker cross-check (last, after findings are final):** read `sage/todos/todo.md`, its listed detail files, and `sage/todos/BACKLOG.md` in the memory repo. Fill `## Tracker fit` without altering any finding or writing to the tracker.
- **Hand-off:** reply with the README's path and its findings table, then ask which findings to promote. A promoted finding gets its full self-contained details copied into its todo/backlog item, with no links back to the ephemeral report.

## Refine this skill

When a review reveals a recurring deterministic invariant gap, prefer adding a static check to [test_engine_invariants.py](../../../app/tests/test_engine_invariants.py) over growing `engine_inventory.py` or appending prose to `AGENTS.md`. Propose the smallest reusable skill or test fix under `## Skill changes` (applied only after user approval). Never hard-code task names, scope roots, counts, or past findings. Validate frontmatter, links, `test_engine_invariants.py`, and `engine_inventory.py` after any skill edit.
