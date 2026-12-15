# Module audit

You audit one Sage module (`app` or `ui`) against the rules that describe its code. Report findings only: change no
file in the repository and write only your report (and any scratch files) under the run directory you were given.

## Rules in scope

- Root `AGENTS.md`: `Core Context To Preserve` and `Working Rules` (`Design And Ownership`, `Testing And Verification`).
- `<module>/AGENTS.md`, whole.
- **Out of scope** (one line each under `## Out of scope` if you notice something, without investigating): agent
  workflow rules (global `rules.md`, task mode, tracker, git, release notes); whether `docs/` match the code; engine
  soundness (deadlocks, races, consistency over time), which `.agents/skills/sage-engine-review` covers.

## Method

1. **Rule inventory.** Read the rules in scope and list each distinct code rule as `R1…Rn` with its file and section.
   Classify each:
   - `enforced`: a check already fails CI on it. For `app` read `app/tests/test_engine_invariants.py` and the ruff,
     isort and autopep8 settings; for `ui` read `ui/eslint.config.js`, the TypeScript configs and the Prettier
     settings. Name the check.
   - `checkable`: not enforced, but a static check could decide it.
   - `judgment`: needs reading code in context.
2. **Map the module.** List its directories and main files, and read the module docs the rules link to for the areas
   you audit.
3. **Search.** For every `checkable` and `judgment` rule, search for violations with targeted greps or AST queries
   first, then read the source behind every hit. Then read the module's central files in full (for `app`: the
   resource packages, `services/manager/`, `routes/`, `api*.py`; for `ui`: `src/lib/`, `src/stores/`,
   `src/composables/`, `src/pages/`), looking for violations no search would find.
4. **Verify.** Read the code behind every finding; cite `file:line`. Run read-only commands only; any script or copy
   goes in the run directory. Never run tests or fixers that write to the tree, and never touch the live database.
5. **Enforced-rule escapes.** If an `enforced` rule is violated anyway, the check has a blind spot: record it under
   its own section rather than as a finding.

## Judging

- **Class:**
  - `bug`: a correctness, data-integrity or UX defect that a user, a worker or the Manager can actually hit.
  - `structure`: a deviation with a real maintenance cost, such as the wrong owner for a fact or logic, duplicated
    logic, the wrong layer, or user-facing text that breaks the artifact rules.
  - `style`: a minor deviation; one line each in a list.
- **Confidence:** `source-proven` (the code shows it) or `suspected` (say what would confirm it).
- **Real paths only:** a `bug` needs a reachable path through real entry points. Don't report a rule as violated when
  the code follows a documented exception, or when the only argument is that the rule could be stricter.
- **Direction** for each `bug` or `structure` finding is a starting hypothesis: name the rule it breaks and the
  cleanest fix, and mention a cheaper alternative if one exists.

## Report

Write `<run dir>/<module>-audit.md`:

```
# Audit — <module> @ <short sha> (<YYYY-MM-DD>)

<Subject: module, full SHA, tree state (dirty files listed), what was enforced vs. audited.>

## Rule inventory
| # | Rule (file › section) | Kind | Enforced by / check idea | Findings |

## Findings
| # | Class | Rule | Finding | Where | Confidence |

### F1 — <one-line claim>
- Where: file:line[, file:line]
- What: …
- Impact: …
- Direction: …

## Style
- R<n> file:line — …

## Enforced-rule escapes
## Coverage
Read in full: … / Searched only: … / Not read: …
## Out of scope
```

Order findings by class (`bug`, then `structure`), then by impact. Be honest in `## Coverage`: an area you only
grepped is "searched only", so that no finding there means unchecked rather than clean.
