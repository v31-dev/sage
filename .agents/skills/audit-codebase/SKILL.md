---
name: audit-codebase
description: Audit Sage's code (app/, ui/) against its AGENTS.md rules: a rule inventory per module, one subagent per group of related rules sweeping the whole module, then a subagent per module that catalogs which rules and findings could become mechanical checks. Use only when the user invokes it.
disable-model-invocation: true
---

# Audit Codebase

Audit each module against the rules that describe its code, then turn what the audit learned into a catalog of
mechanical checks (invariant tests, lint rules) that would keep it audited. Findings only: change no code, tests, docs
or tracker.

One pass over a whole module spreads its attention across every rule and misses violations a later run finds. So each
pass audits a few related rules across the whole module, and every finding lists all instances of its pattern, so
that fixing it fixes the class rather than the one site that was reported.

## Inputs

- **Modules:** the ones named in the invocation (`app`, `ui`); both when none is named.
- **Subject:** the working tree at the current commit. Record the full SHA and `git status --short` (a dirty tree is
  normal here; audit it as it is).
- **Previous audit:** the newest `NN-codebase-audit.md` detail file in `sage/todos/` or `sage/todos/archive/*/` of the
  memory repo (see `AGENTS.md` › Agent Memory), and the commit SHA it audited. None on a first run.
- **Run directory:** `<session scratchpad>/audit-<short-sha>-<YYYYMMDD>/` (append `-2` on same-day reruns). Never write
  in the code or memory repo.

## Phases

Each phase runs as its own subagent: a general-purpose agent that inherits this session's model and effort (set
neither). Give each one only the prompt below with its values filled in; it reads its own instructions file. Where the
client has no subagents, run the same phases inline, one after another.

1. **Inventory** (one per module, in parallel):
   > Follow `.agents/skills/audit-codebase/inventory.md` for module `<module>` at commit `<full sha>`, with previous
   > audit `<detail file path>` at commit `<previous sha>` (or "none"). Write the inventory to
   > `<run dir>/<module>-inventory.md`. Reply with its path and the names of its rule groups only.
2. **Group audit** (one per rule group, all in parallel, started as soon as its module's inventory is done):
   > Follow `.agents/skills/audit-codebase/group-audit.md` for group `<group>` of module `<module>` at commit
   > `<full sha>`, from the inventory `<run dir>/<module>-inventory.md`. Write the report to
   > `<run dir>/<module>-<group>-audit.md`. Reply with the report's path and its finding counts only.
3. **Checks catalog** (one per module, started as soon as all of that module's group audits are done):
   > Follow `.agents/skills/audit-codebase/checks-catalog.md` for module `<module>` at commit `<full sha>`, from the
   > inventory `<run dir>/<module>-inventory.md` and the group reports `<run dir>/<module>-*-audit.md`. Write the
   > catalog to `<run dir>/<module>-checks.md`. Reply with the catalog's path and its candidate counts only.
4. **Merge** (this session, after every subagent has reported):
   - Read the reports. Merge findings that two groups reported for the same code into one, naming both rules, and
     number each module's findings once. Check each line under `Noticed outside the group` against the owning
     group's report; read the code behind any the group missed and add it as a finding if it holds.
   - For every `bug` finding, read the cited lines yourself and drop or downgrade any that don't hold; say which in
     the summary. Run its **Sweep** search yourself and add any instance the report missed.
   - Tracker cross-check, last: read `sage/todos/todo.md`, its open detail files, `sage/todos/BACKLOG.md` and the
     previous audit's detail file in the memory repo, and mark each finding and check candidate as already tracked
     (with the item), related, new, a regression of a previous fix, or previously closed (with the item and its
     reason, so the user sees the disagreement). Don't change a finding to fit the tracker.
   - Write `<run dir>/README.md`: subject (SHA, tree state, modules, previous audit), a table of the verified `bug` and
     `structure` findings across modules (`# | Module | Class | Finding | Instances | Where | Tracker`), the top check
     candidates (`# | Module | Check | Mechanism | Value | Tracker`), what each group report's Coverage section says
     was not read, and links to every report.

## Hand-off

Reply with the README's path, the findings table, the top check candidates and the coverage gaps. Then ask which
findings or candidates to promote to the tracker. A promoted item gets its full self-contained details copied into its
detail file, with no link back to the scratch reports, including each finding's **Sweep** line: its fix covers every
hit of that search, and a check proposed for it must flag every one of those hits.
