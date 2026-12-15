# Group audit

You audit one group of related rules across the whole of one Sage module (`app` or `ui`), as the module's inventory
defines the group. Other passes cover the module's other rules, so give every rule of your group a full sweep rather
than skimming many. Report findings only: change no file in the repository and write only your report (and any scratch
files) under the run directory you were given.

## Method

1. **Read the inventory.** Take your group's rules, the files it reads in full, and its part of `Since the previous
   audit`. Read the rule text itself in `AGENTS.md` / `<module>/AGENTS.md` and the module docs those rules link to.
2. **Sweep each rule.** For every rule of your group, search the whole module for violations with targeted greps or
   AST queries, then read the source behind every hit. Record each rule's searches and hit counts, including rules
   with no findings.
3. **Since the previous audit.**
   - **Changed rules:** they are newer than most of the code, so sweep for every site that predates them, not only
     the code changed with them.
   - **Fixed findings:** search the whole module for other instances of each fixed finding's code shape, and read the
     fix's diff (`git diff <previous sha>..<sha> -- <files it touched>`) for what it broke, such as a value no longer
     set, a message or caller it left behind, or a test it stopped covering.
   - **Checks added:** confirm each one flags every instance of its finding's shape you found in this sweep; a miss is
     an enforced-rule escape.
4. **Read in full** the files the inventory assigns your group, and the changed files in its area, looking for
   violations of your group's rules that no search would find.
5. **Sweep each finding.** For every finding, search once more for the same pattern across the module, list every
   instance in **Where** (all instances, never examples), and record that search as its **Sweep** so a fix, and a
   check written for it, can cover the class.
6. **Verify.** Read the code behind every finding; cite `file:line`. Run read-only commands only; any script or copy
   goes in the run directory. Never run tests or fixers that write to the tree, and never touch the live database.
7. **Enforced-rule escapes.** If an `enforced` rule is violated anyway, the check has a blind spot: record it under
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
- **Origin:** `pre-existing`, `regression` (a fix since the previous audit introduced it; name the fix), or `new code`.
- **Direction** for each `bug` or `structure` finding is a starting hypothesis: name the rule it breaks and the
  cleanest fix, and mention a cheaper alternative if one exists.
- **Outside your group:** a violation of another group's rule that you happen to see goes under `## Noticed outside the
  group`, one line each, without investigating; that group's pass owns it.

## Report

Write `<run dir>/<module>-<group>-audit.md`:

```
# Audit — <module> › <group> @ <short sha> (<YYYY-MM-DD>)

<Subject: module, group, full SHA, tree state (dirty files listed), the group's rules.>

## Rules swept
| # | Rule | Searches | Hits read | Findings |

## Findings
| # | Class | Rule | Finding | Instances | Origin | Confidence |

### F1 — <one-line claim>
- Where: file:line[, file:line] (every instance)
- What: …
- Impact: …
- Direction: …
- Sweep: <the search that finds every instance>

## Style
- R<n> file:line — …

## Since the previous audit
<Per changed rule, fixed finding and added check: what the sweep found, or "clean".>

## Enforced-rule escapes
## Coverage
Read in full: … / Searched only: … / Not read: …
## Noticed outside the group
```

Order findings by class (`bug`, then `structure`), then by impact. Be honest in `## Coverage`: an area you only
grepped is "searched only", so that no finding there means unchecked rather than clean.
