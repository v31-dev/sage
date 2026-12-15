# Inventory

You prepare one Sage module (`app` or `ui`) for audit: list the rules that describe its code, record what changed
since the previous audit, and split the rules into groups that separate audit passes each sweep across the whole
module. Don't search for violations here. Change no file in the repository; write only your inventory (and any scratch
files) under the run directory you were given.

## Rules in scope

- Root `AGENTS.md`: `Core Context To Preserve` and `Working Rules` (`Design And Ownership`, `Testing And Verification`).
- `<module>/AGENTS.md`, whole.
- **Out of scope:** agent workflow rules (global `rules.md`, task mode, tracker, git, release notes); whether `docs/`
  match the code; engine soundness (deadlocks, races, consistency over time), which `.agents/skills/sage-engine-review`
  covers.

## Method

1. **Rule inventory.** Read the rules in scope and list each distinct code rule as `R1…Rn` with its file and section.
   Classify each:
   - `enforced`: a check already fails CI on it. For `app` read `app/tests/test_engine_invariants.py` and the ruff,
     isort and autopep8 settings; for `ui` read `ui/eslint.config.js`, the TypeScript configs and the Prettier
     settings. Name the check.
   - `checkable`: not enforced, but a static check could decide it.
   - `judgment`: needs reading code in context.
2. **Map the module.** List its directories and main files, and the module docs the rules link to. Name the central
   files a group must read in full (for `app`: the resource packages, `services/manager/`, `routes/`, `api*.py`; for
   `ui`: `src/lib/`, `src/stores/`, `src/composables/`, `src/pages/`).
3. **Since the previous audit** (skip on a first run). Using `git log` and `git diff <previous sha>..<sha>`:
   - **Changed rules:** each rule added or reworded in `AGENTS.md` or `<module>/AGENTS.md` since then. Existing code
     predates them, so the whole module needs a sweep for each.
   - **Fixed findings:** each finding of this module the previous audit's detail file marks fixed, as its rule and the
     code shape it named (not its one site), plus the files its fix touched. A fix that corrected the reported site
     can leave siblings of the same shape, and can itself break something nearby.
   - **Checks added:** invariant tests or lint rules added since, with the finding each was added for.
   - **Changed files:** the module's files changed since (`git diff --stat`), grouped by area.
4. **Groups.** Split the rules into 3–6 groups of related rules that share searches and files (for example ownership
   and layout; commands, writes and error text; locks, `Fact`s and updates; settings and external clients; tests and
   migrations), at most about ten rules each. Every `checkable` and `judgment` rule belongs to exactly one group; each
   `enforced` rule goes to the group whose area it covers, which looks for escapes. For each group give:
   - a short kebab-case name;
   - its rules;
   - the central files it reads in full, so that every central file is read by at least one group;
   - the changed rules, fixed findings and checks added that fall under its rules, and the changed files in its area.

## Report

Write `<run dir>/<module>-inventory.md`:

```
# Inventory — <module> @ <short sha> (<YYYY-MM-DD>)

<Subject: module, full SHA, tree state; previous audit and its SHA, or "first run".>

## Rule inventory
| # | Rule (file › section) | Kind | Enforced by / check idea | Group |

## Module map

## Since the previous audit
### Changed rules
### Fixed findings
| Previous # | Rule | Code shape | Fix touched | Group |
### Checks added
### Changed files

## Groups
### <group> — <one line>
- Rules: …
- Read in full: …
- Since the previous audit: …
```
