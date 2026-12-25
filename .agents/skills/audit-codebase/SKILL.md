---
name: audit-codebase
description: "Use only when the user explicitly invokes audit-codebase. Audit Sage's app or UI against one group of its AGENTS.md rules and report every violation."
---

# Audit Codebase

Run only when the user explicitly invokes this skill. A general review or validation request does not qualify.

Audit one module (`app` or `ui`) against one group of the rules that describe its code. A pass over every rule at once spreads its
attention and misses violations that a later run finds, so each run takes a few related rules through the whole module, and every finding
lists all instances of its pattern.

Report findings only: change no code, tests, docs, rules or tracker, and propose no fixes, checks or tests. Those are worked out later, in
another session.

## Modes

A group is a heading of rules in an `AGENTS.md`, with everything under it: the module's own (`##` in `<module>/AGENTS.md`), or one of the
root's that apply to both modules (`Core Context To Preserve` and the `###` headings under `Working Rules`).

- **A module and a group,** such as `app Database & Commands`: audit it. A name that is shortened but clear will do.
- **Anything less, or several:** audit nothing. Show what this prints, a line for each possible run, and ask which one to run:
  ```bash
  for module in app ui; do
    { sed -n 's/^## //p' $module/AGENTS.md; echo 'Core Context To Preserve'; sed -n 's/^### //p' AGENTS.md; } | sed "s|^|/audit-codebase $module |"
  done
  ```

Each run is one group in one module, in this session: **use no subagents,** and don't go on to another group after it.

**Out of scope:** how an agent works (task mode, tracker, git, builds, release notes), whether `docs/` match the code, and engine soundness
(deadlocks, races, consistency over time), which `.agents/skills/sage-engine-review` covers. Of the queue's rules, audit how the code is
written and placed, not whether its interleavings are safe.

## Before a run

- **Subject:** the working tree at the current commit. Record the full SHA and `git status --short` (a dirty tree is normal here; audit it
  as it is).
- **Stay independent:** until the findings are final, don't open or search the tracker, its backlog, the reports of other runs, or
  the scenario catalogue (`docs/scenarios.md` and `docs/scenarios/`), whose flags are an earlier run's findings. That holds also where a rule
  links to it, and for searches across `docs/`.
- **Run directory:** `<session scratchpad>/audit-<module>-<short-sha>-<YYYYMMDD>/` (append `-2` on same-day reruns). Write nowhere else.
- **Don't change this skill during a run.** If an instruction is out of date, say so in the hand-off, with what you saw and the smallest
  fix, for a separate session.
- **Work on the code only,** or on scratch copies in the run directory. Never open the live dev database (`data-gitignore/`), not even to
  read it, and never contact a live service. A doubt that reading can't settle may be tried with a script that writes only to the run
  directory, against a throwaway database. Never run tests or fixers that write to the tree.

## Run

1. **Rules.** Read all of the root and the module's `AGENTS.md`, and the docs that the group's rules link to. List the group's rules as
   `R1…Rn`, each distinct demand its own, and leave out those that say nothing about this module's code or
   tell an agent how to work, such as how to open the live database. Mark each:
   - `enforced`: a check already fails CI on it. For `app` see `app/tests/test_engine_invariants.py`, `app/tests/conftest.py` and the ruff,
     isort and autopep8 settings; for `ui` see `ui/eslint.config.js`, the scanning tests in `ui/tests/`, and the TypeScript and Prettier
     settings. Name the check.
   - `open`: everything else.
2. **Read** in full the files where these rules matter most, before searching: the owners the rules name, and the code they are mostly
   about. Batch it: use the file reading tool, many files in one turn, since each further turn reads the whole context
   again and long shell output is cut off.
3. **Sweep each rule** across the whole module with targeted greps or AST queries, several to a call, and read the source behind every hit.
   Record each rule's searches and hit counts, also where nothing was found. For an `enforced` rule, look for what its check can't see.
4. **Sweep each finding.** Search once more for its pattern across the module and list every instance, never examples. Record that search
   as its **Sweep**: whoever fixes the finding covers the class with it.
5. **Verify.** Read the code behind every finding again, now trying to disprove it: the exception a rule or doc states, or the guard or
   caller that makes a `bug` unreachable. Drop or downgrade what doesn't hold, and say in the report which.
6. **Tracker, last:** read `sage/todos/todo.md`, its open detail files and `sage/todos/BACKLOG.md` in the memory repo
   ([Agent Memory](../../../AGENTS.md#agent-memory)), and mark each finding as tracked (with the item), related or new. No finding is changed
   or dropped for it.

## Judging

- **Class:**
  - `bug`: a correctness, data-integrity or UX defect that a user, a worker or the Manager can actually hit, by a path through real entry
    points.
  - `structure`: a deviation with a real maintenance cost, such as the wrong owner for a fact or logic, duplicated logic, the wrong layer,
    or user-facing text that breaks the rules for it.
  - `blind spot`: an `enforced` rule that is violated where its check doesn't see it, or a check that misses existing code that could break
    it (say whether anything is violated today).
  - `rule`: the rule itself is at fault. It describes code that is gone, contradicts or repeats another, is too unclear to audit, or
    makes the code worse where it is followed. A rule without violations isn't at fault for that, since it may be what prevents them.
  - `style`: a minor deviation; one line each in a list.
- **Frequency:** how the violation is met, which changes neither its class nor whether it is reported: `normal use`, `rare` (it needs a fault
  or a narrow timing), `outside normal use` (it needs an absurd value or a hand-made request), or `never seen` (nothing a user or Sage does
  shows it, as with most `structure`). Say in **Impact** what it takes. Weighing it is up to the user.
- **Confidence:** `source-proven` (the code shows it) or `suspected` (say what would confirm it).
- Code that follows an exception which the rules state is no violation, and neither is code that a stricter rule would forbid.
- **No findings is a valid result.** Don't stretch a rule to avoid an empty report.

## Report

Write `<run dir>/README.md`:

```
# Audit — <module> › <group> @ <short sha> (<YYYY-MM-DD>)

<Subject: module, group, full SHA, tree state (dirty files listed).>

## Rules
| # | Rule | Enforced by | Searches | Hits read | Findings |

## Findings
| # | Class | Frequency | Rule | Finding | Instances | Confidence | Tracker |

### F1 — <one-line claim>
- Where: file:line[, file:line] (every instance)
- What: …
- Impact: …
- Sweep: <the search that finds every instance>

## Style
- R<n> file:line — …

## Dropped
## Coverage
Read in full: … / Searched only: … / Not read: …
## Noticed outside the group
```

Order findings by class as above, then by impact. An area you only searched is "searched only", so that no finding there means unchecked
rather than clean. A violation of another group's rule that you happen to see goes under the last heading in one line, without
investigating.

## Hand-off

Reply with the README's path, the findings table, the coverage gaps, what was noticed outside the group, and anything wrong with this skill.
Then ask which findings to promote to the tracker. A promoted one gets its full self-contained details copied into its detail file, its
**Sweep** included, with no link back to the scratch report.

## Refine this skill

In a session of its own, never during a run.

New rules and headings need no edit here: a rule belongs to the heading it is written under, and the list reads the headings. These do:

- **A root heading** of rules about code outside `Working Rules`: [Modes](#modes) names the one there is, in the text and in the command.
- **A new module** beside `app` and `ui`, or a check that moved: [Modes](#modes) and step 1 of [Run](#run) name them.

Validate the frontmatter, the links and the command after any edit.
