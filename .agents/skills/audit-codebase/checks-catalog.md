# Checks catalog

You read one module's inventory and group audit reports and catalog where mechanical checks could take over from
review: new checks, blind spots in existing ones, and unit tests the findings call for. You also name rules that no longer
earn their place. You write no tests and change
no file in the repository. Prototypes and scratch output go in the run directory only.

## Read first

- The inventory you were given: its rule inventory (`checkable` rules, the check ideas).
- Every group report you were given: its findings with their **Sweep** searches and its enforced-rule escapes.
- The module's existing check machinery:
  - `app`: `app/tests/test_engine_invariants.py`, including its shared helpers (`_codebase`, `direct_io_calls`,
    `resolve_calls`) and what they can and cannot resolve, and the ruff settings.
  - `ui`: `ui/eslint.config.js` (including its `no-restricted-*` rules), the TypeScript configs, and how `ui/tests/`
    is laid out.
- The testing rules in root `AGENTS.md` (`Testing And Verification`) and `<module>/AGENTS.md`.

## Catalog

1. **New checks.** For each `checkable` rule and each finding pattern that recurs or could recur:
   - **Rule** (the `R#` from the inventory) and the findings it would have caught.
   - **Mechanism:** extend an existing invariant test, add a new one, an ESLint rule (built-in, `no-restricted-syntax`
     selector, or plugin), a ruff rule, or a TypeScript setting. Prefer extending machinery that already exists.
   - **Sketch:** what it matches, in a few lines of pseudocode, a selector or an AST pattern.
   - **Today:** what it would flag on the current tree, which should include every instance its findings' **Sweep**
     lists. Prototype it in the run directory when that's cheap (a grep, a short AST script, an
     `npx eslint --rule '…'` run, or a copy of the tree) and report the hits; otherwise say "not prototyped".
   - **False positives:** how likely, and how they'd be handled.
   - **Value:** high, medium or low, given how much review effort it replaces and how likely the rule is to regress. A
     check has to earn its place, since every later change must satisfy it: leave a low one to review (section 4).
2. **Blind spots in existing checks.** Where a current check misses cases (an enforced-rule escape, or a construct its
   helpers can't resolve): show a real instance from the codebase, what improving the check would cover, and which
   other checks share the same blind spot. A check written for one finding often covers only the shape of the
   reported site.
3. **Unit tests the findings call for.** For each `bug` finding: whether a unit test would have caught it, what it
   would assert, and where it belongs. Follow the repo's testing rules: test Sage's own behavior and real local state,
   and mock external services only to set up scenarios. No tests that mirror mock call sequences.
4. **Leave to review.** Rules that should stay judgment, one line each with the reason (too many false positives,
   needs runtime context, or the cost of the machinery outweighs the risk).
5. **Rules to remove or shorten.** For each, quote the rule and say what goes and what stays:
   - prose that an `enforced` rule's check already covers, when its failure message tells how to comply. Keep the part
     the check can't see, and the principle behind it;
   - a rule that repeats another, or describes code that is gone;
   - a rule whose violations cost nothing: the groups' findings against it are all `style`, or following it makes the code
     worse.

   A rule without findings isn't useless for that, since it may be what prevents them.

## Report

Write `<run dir>/<module>-checks.md`:

```
# Checks catalog — <module> @ <short sha> (<YYYY-MM-DD>)

<From which inventory and group reports; how many candidates of each kind; what was prototyped.>

## New checks
| # | Rule | Mechanism | Would flag today | False positives | Value |

### C1 — <check>
…

## Blind spots in existing checks
## Unit tests the findings call for
## Leave to review
## Rules to remove or shorten
| # | Rule | Change | Why |
```

Order each section by value against cost. Don't hard-code task names, counts or specific past findings into a check
sketch where a structural pattern would do.
