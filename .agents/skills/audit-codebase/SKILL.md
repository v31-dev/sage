---
name: audit-codebase
description: Audit Sage's code (app/, ui/) against its AGENTS.md rules, one subagent per module, then a follow-up subagent per module that catalogs which rules and findings could become mechanical checks. Use only when the user invokes it.
disable-model-invocation: true
---

# Audit Codebase

Audit each module against the rules that describe its code, then turn what the audit learned into a catalog of
mechanical checks (invariant tests, lint rules) that would keep it audited. Findings only: change no code, tests, docs
or tracker.

## Inputs

- **Modules:** the ones named in the invocation (`app`, `ui`); both when none is named.
- **Subject:** the working tree at the current commit. Record the full SHA and `git status --short` (a dirty tree is
  normal here; audit it as it is).
- **Run directory:** `<session scratchpad>/audit-<short-sha>-<YYYYMMDD>/` (append `-2` on same-day reruns). Never write
  in the code or memory repo.

## Phases

Each phase runs as its own subagent: a general-purpose agent that inherits this session's model and effort (set
neither). Give each one only the prompt below with its values filled in; it reads its own instructions file. Where the
client has no subagents, run the same phases inline, one after another.

1. **Module audit** (one per module, in parallel):
   > Follow `.agents/skills/audit-codebase/module-audit.md` for module `<module>` at commit `<full sha>`. Write the
   > report to `<run dir>/<module>-audit.md`. Reply with the report's path and its finding counts only.
2. **Checks catalog** (one per module, started as soon as that module's audit is done):
   > Follow `.agents/skills/audit-codebase/checks-catalog.md` for module `<module>` at commit `<full sha>`, from the
   > audit report `<run dir>/<module>-audit.md`. Write the catalog to `<run dir>/<module>-checks.md`. Reply with the
   > catalog's path and its candidate counts only.
3. **Merge** (this session, after every subagent has reported):
   - Read the reports. For every `bug` finding, read the cited lines yourself and drop or downgrade any that don't
     hold; say which in the summary.
   - Tracker cross-check, last: read `sage/todos/todo.md`, its open detail files and `sage/todos/BACKLOG.md` in the
     memory repo, and mark each finding and check candidate as already tracked (with the item), related, or new.
     Don't change a finding to fit the tracker.
   - Write `<run dir>/README.md`: subject (SHA, tree state, modules), a table of the verified `bug` and `structure`
     findings across modules (`# | Module | Class | Finding | Where | Tracker`), the top check candidates
     (`# | Module | Check | Mechanism | Value | Tracker`), what each audit's Coverage section says was not read, and
     links to the four reports.

## Hand-off

Reply with the README's path, the findings table, the top check candidates and the coverage gaps. Then ask which
findings or candidates to promote to the tracker. A promoted item gets its full self-contained details copied into its
detail file, with no link back to the scratch reports.
