---
name: scenario-catalog
description: "Use only when the user explicitly invokes scenario-catalog. Enumerate what Sage does in every scenario from the code, bring docs/scenarios.md up to date, and suggest refinements to its categories and to the behaviour patterns."
---

# Scenario Catalog

Run only when the user explicitly invokes this skill. A general review, debugging or documentation request does not
qualify.

[docs/scenarios.md](../../../docs/scenarios.md) says what happens in each scenario **today**. This skill is the only one
that updates it: other work neither has to read it nor keep it in step. The catalogue describes behaviour; the
[patterns](../../../docs/backend.md#recovery) say what behaviour is wanted, and ⚠️ with a pattern's
number marks where the two differ. A flag that can't name a pattern is wrong, or a pattern is missing: say which in step 4
and don't add the flag. A flag stays until the code or the
pattern changes: no difference is marked as accepted.

**No change is a valid result.** A catalogue that still matches the code needs no new entries, no new category and no
rule change. Never stretch for one: an entry earns its place only when it tells the reader something no existing entry
does. Rewording an entry that is already true is not a change.

This is not a bug hunt. An entry's text records what happens without judging it; its flag is the only judgement. Change no code, tests, rules or other docs.

## Inputs

- **Subject:** the working tree at the current commit. Record the full SHA and `git status --short`. A dirty tree is
  normal; catalogue it as it is and say so.
- **Focus:** the whole catalogue unless the invocation names an area (a group, a feature) or a change (a revision range).
- **Passes:** one, unless the user asks for more. Passes find different things, so a first run over a new area can be
  worth two or three. Run them one after another, and stop early once a pass adds nothing that matters. A whole-catalogue
  pass reads much of the code: tell the user it is expensive before starting more than one.
- **Run directory:** `<session scratchpad>/scenarios-<short-sha>-<YYYYMMDD>/` (append `-2` on same-day reruns). Only this
  session writes `docs/scenarios.md`, and only in step 3.

## Phases

1. **Find what went stale** (this session):
   - Run `python3 -I .agents/skills/scenario-catalog/scripts/check_catalog.py` from the repo root. An entry whose file or
     function is gone has to be checked again.
   - Compare the ⚠️ flags with the patterns as they read now, since a changed pattern can make a flag wrong or missing even
     when no code changed.
   - Read `git log --oneline` and `git diff --stat` from the catalogue's "Last checked" commit to the working tree. List
     the entries whose files changed in a way that could change behaviour.
2. **Enumerate** (one general-purpose subagent per pass, with a fresh context, following the global rules for model and
   effort). Give it only this prompt with its values filled in. Where the client has no subagents, do it inline before
   opening the catalogue.
   > Follow **Enumerate** and **What an entry says** in `.agents/skills/scenario-catalog/SKILL.md` for
   > `<whole catalogue | area | change>` at commit `<full sha>`. Write only under `<run dir>/pass-<n>/`. Reply with the
   > path to your candidates and their counts, the disagreements, and the areas you covered least. Do not delegate.
3. **Verify and merge** (this session, after each pass):
   - Read the code behind every candidate and every stale entry before changing the catalogue. Drop candidates that are
     wrong, already covered, or only a rewording.
   - Correct entries that no longer hold, remove those whose situation can't happen any more, and add the new ones to
     their group, a variant under its scenario. Mark each as the catalogue's legend says. Judge the ending of the operation
     itself, not only of the application. The markers and flags of existing entries may be corrected too: the user reviews
     the result before committing it.
   - Settle each disagreement from the code. If it can't be settled by reading, keep the entry and add "(not verified)".
   - Set "Last checked" to the subject's short SHA only after a whole-catalogue pass or a check of every change since the
     last one. Run the check script again; it must report no problems.
4. **Step back** (this session, once). Report these as suggestions only, and leave them out when there are none:
   - **Categories:** suggest a change when several entries fit no marker, or one marker hides a difference that matters
     to the reader. One awkward entry is not enough. Change the categories themselves only after the user agrees.
   - **Patterns:** group the ⚠️ entries by number, then by cause. The decision belongs to the cause, not to each entry. For
     each cause suggest one of two: change the code, which is the usual answer, or change the pattern.
     The patterns state principles, not cases: an outlier is first an entry in the catalogue. Suggest a pattern change only
     when its principle is wrong, unclear or contradicts another, never to list another case. A rare scenario seldom justifies one: judge it by "How much a failure deserves" in
     [AGENTS.md](../../../AGENTS.md#core-context-to-preserve).

## Enumerate

1. **Stay independent.** Don't open `docs/scenarios.md`, the tracker, or another pass's folder until your own draft is
   finished.
2. Read `AGENTS.md`, `app/AGENTS.md` and `docs/` for orientation, then establish each behaviour from the code: `app/` and,
   for what is shown, `ui/src`. Where docs and code differ, the code is what happens.
3. Cross each thing that can start work with each thing that can go wrong at each stage of it:
   - **Starts:** Deploy (image, Git build, Deploy all), Stop, Delete, backups (by hand and scheduled, with and without a
     backup command, container running or stopped), restores, acknowledging a restore, Emergency mode, settings,
     import/export/clone, domains, certificates, builds, adding, removing or rebooting a worker, worker setup, platform
     backup and restore, pause, upgrade, and what nobody asked for (a crash, an unhealthy container, a change by hand on
     the worker, a full disk, a missing or unreadable record).
   - **Goes wrong:** a command fails; the connection is lost briefly or for long, before, during and after the effect;
     reports stop while SSH works, and the reverse; the manager stops cleanly or is killed; the worker reboots; another
     request arrives meanwhile; S3, Cloudflare or a registry is unavailable; two of these together, only where the result
     differs in a way worth knowing.
4. Write the draft to `draft.md` in your folder. Only then open the catalogue and write `candidates.md`: scenarios it
   doesn't cover, entries the code contradicts, and entries whose situation can't happen any more, each with `file:line`
   evidence. An empty list is a valid result. Don't edit the catalogue.

## What an entry says

One to three short sentences in plain words, with no function names in them: what happens to the application or the thing
acted on, what the user sees (status words as the page shows them, notice, history), what Sage does next by itself and
whether it gives up, and what the user must do. Variants with the same outcome share an entry. End with where it is
decided, as `path:function` for Python and the path alone otherwise, never a line number. Add "(not verified)" where you
inferred it.

## Hand-off

Reply with what changed in the catalogue (added, corrected, removed, or no change), the entries most worth knowing, the
areas covered least, and any suggestions from step 4. Then ask which suggestions to take up. A suggestion about code goes
to the tracker only when the user says so, with its details copied in full.
