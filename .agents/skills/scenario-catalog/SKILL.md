---
name: scenario-catalog
description: "Use only when the user explicitly invokes scenario-catalog. Work out the categories of docs/scenarios.md from the code, or bring one category's file up to date with every scenario Sage has in it. Load it alone, before opening any file: it says which have to stay closed."
---

# Scenario Catalog

Run only when the user explicitly invokes this skill. A general review, debugging or documentation request does not
qualify.

[docs/scenarios.md](../../../docs/scenarios.md) says what happens **today** in every scenario of Sage: what users do, what Sage
does by a schedule or by itself, and what happens outside it. Someone debugging Sage looks their situation up in it, however
rare or ordinary it is. It holds the introduction, the legend and the categories, each with its scope and the commit it was last
checked at; the entries are in a file for each category, `docs/scenarios/<category>.md`. This skill is the only one that updates
them: other work neither has to read them nor keep them in step.

The result is a record of one commit, and evidence for a review that the user does afterwards in another session. That review
works out causes, fixes and tests, so propose none here. This is not a bug hunt: an entry's text records what happens without
judging it; its flag is the only judgement. Change no code, tests, rules or other docs.

## Modes

The invocation names one. If it doesn't, or names several categories, run neither: show what `check_catalog.py` prints of each category
(its number of entries, when it was last checked, and what changed since in the files its entries name) and any files that no entry
names, which are a reason for a categories run. Then ask which to run: one of the categories, or the categories mode. While there are no
categories, offer only that mode.

- **Categories:** work out the categories from the code, then compare the catalogue's headings and entries with them. The entries are
  judged by their text, not verified in the code. No entry is written or reworded.
- **One category:** enumerate it from the code, completely, and reconcile the result with its entries.

One run reads much of the code, so each covers one category, in this session: **use no subagents,** and don't go on to another
category after it.

## Before either

- **Subject:** the working tree at the current commit. Record the full SHA and `git status --short`. A dirty tree is
  normal; catalogue it as it is and say so.
- **Stay independent.** The tracker stays closed for the whole run, its index too, so that known findings neither lead the run nor get
  left out as known. Don't open earlier versions of the catalogue, in git or elsewhere, or the folders of other runs.
- **Read only the frame of the catalogue:** its introduction and legend (`sed '/^## /q' docs/scenarios.md`), and its headings with their
  scopes (`grep -E '^(##|_)' docs/scenarios.md`). The files in `docs/scenarios/` stay closed until the step that opens them, and in a
  categories run the headings too, until step 4.
- **Work on the code only,** or on scratch copies in the run directory. Never open the live dev database (`data-gitignore/`), not even to read
  it, and never contact a live service.
- **Don't change this skill or its scripts during a run.** If an instruction is out of date or a script is wrong, say so in the hand-off, with
  what you saw and the smallest fix, for a separate session. If a script fails, do its check by hand and say that you did.
- **Run directory:** `<session scratchpad>/scenarios-<short-sha>-<YYYYMMDD>/`, always a new one: append the next free number if it
  exists.

## Categories

A scenario belongs to what it happens to, not to what caused it. Each category has its scope in one line: what it is about, and what a reader
might look for in it that is in another category. It names no finding or expected outcome.

1. List what can start work: `python3 -I .agents/skills/scenario-catalog/scripts/list_starts.py`.
2. Work out the categories from the code, before looking at the catalogue's headings. Group the starts by what a user would look up: the thing
   affected, or the operation on it. Place what has no start in the code, from [what counts as a scenario](#what-counts-as-a-scenario): with
   the group it happens to, or in a group of its own when it happens to many. Size each group so that one run can read all of its code:
   split what is too big, and join small ones that share most of theirs.
3. Write `<run dir>/plan.md`: each category with its scope and the ids of its starts, each start in one category. Check it with
   `list_starts.py --missing <run dir>/plan.md`.
4. **Without headings in the catalogue,** write yours into `docs/scenarios.md`, in the order a user would look for them: `###` headings as below, under `##`
   headings where that helps to scan them. The run ends here.
5. **With headings,** read the whole catalogue, each category's file included, and compare it with your plan. Judge the entries by their text, and open the code behind one only
   where that leaves a doubt: what it happens to, or whether two that look like doubles differ. Whether entries are true or complete is for
   the runs on their category.
   - **Headings:** look for a category or part of one that only your plan has, one that is too big or too small, two that overlap, a scope that
     no longer says what its entries are about, and entries that would make a category of their own. A heading that differs from yours but
     serves as well stays, and one that was never checked isn't too small for having no entries.
   - **Entries:** look for one that another category's scope fits better, and for the same scenario in two categories.
   - **Flags:** look for entries that end the same way and have another ending mark or other flags, also within one category. The
     [flags](#flags) say which is right; open the code where the texts don't settle it.
6. Hand off one list of proposed changes: headings and scopes to change, entries to move (from, to and why), marks to change (from, to and why), and doubles to merge (which stays, and
   what it takes over from the other), each entry by its category and [number](#numbers). Change the files only after the user agrees, moving
   entries as they are but for their number, which the new file gives them. No change is a valid result.

```
### <Category>

_<Scope in one line.>_
_Last checked: never._
```

### A category's file

A category gets its file with its first entry, named after the title in lower case with hyphens. Its heading then links it,
`### [<Category>](scenarios/<category>.md)`. A renamed category renames its file.

```
# <Category>

The marks, and what this category covers, are explained in [Scenarios](../scenarios.md).

<entries>
```

### Numbers

Each entry has a number in its category's file and a variant its entry's number with a letter, so that "Builds 12a" names it anywhere. They are
there to refer to, not to show an order: an entry keeps its number for good, also when it is corrected or stands elsewhere in the file, and a gap
left by a removed one isn't filled again. Write new entries where they belong and without a number; `check_catalog.py --number` gives them the next ones.

## One category

1. **Plan:** the category's scope as the catalogue has it decides what is in it. Write `<run dir>/plan.md`: the scope, and the ids of the starts that
   belong to it, from `list_starts.py`, and of no others. One that sets off work in several categories, such as a daily job, belongs to
   each of them for its part.
2. **Read** `AGENTS.md`, `app/AGENTS.md` and the parts of `docs/` on the category for orientation, then its code in full, with what it calls:
   `app/`, and `ui/src` for what is offered, disabled and shown. Where docs and code differ, the code is what happens. Batch it: use the file
   reading tool, many files in one turn, since each further turn reads the whole context again and long shell output is cut off.
3. **Enumerate** into `<run dir>/entries.md`. The list has to be complete: don't leave a scenario out because it seems unimportant or
   works as designed.
   - Go through the starts, one after another, and cross each with [what can go wrong](#what-can-go-wrong). Then go through
     [what counts as a scenario](#what-counts-as-a-scenario) for what no start covers.
   - Search the category's code for each notice, refusal, status word, timeout, limit and retry: a scenario has to lead to it.
   - Number every scenario, a variant under its scenario, with its evidence as `path:function` on a line below it. These numbers are the
     run's own, not the catalogue's.
4. **Check the coverage** in `<run dir>/coverage.md`: a table of the starts, by their ids, by the lines of [what can go wrong](#what-can-go-wrong),
   each cell with the entries' numbers or why there is none ("same as 12", "can't happen: …"). Fill the gaps. Then
   `list_starts.py --missing <run dir>/plan.md <run dir>/coverage.md` has to find none. The table is there to find gaps, so it is
   written and passes that check before any file in `docs/scenarios/` is opened or written.
5. **Reconcile.** Only now open the category's file, and those of the others only where a scope borders on this one or the search below leads.
   - Write into `<run dir>/merge.md` what became of each of your entries: added, in the catalogue already (which entry), another category's, or
     wrong. None is dropped as minor.
   - Open the code again behind every entry that gets a flag or that corrects or contradicts another, and behind every claim that
     something isn't told, noticed, shown or tried again. List each of them in `merge.md` with the line that proves it, copied from the
     code as `path:line`.
   - Correct entries that no longer hold, and remove those whose situation can't happen any more. One that you didn't find isn't wrong for
     that: check it in the code. `git diff` from the category's "Last checked" commit shows what changed since, or, if this clone doesn't have it,
     from the last commit before its date.
   - What can't be settled by reading stays, with "(not verified)".
   - Search the other categories' files for the `path:function` that each of your entries ends with, and for its situation.
   - **A scenario stands once,** in the category whose scope fits it best. If that is another category, add yours there only if it is
     missing. If it is this one, move the other's entry here, with what only it says and without its number. Two entries on one event both stay only where they
     tell of different things, such as the worker and its certificate.
   - Where two entries that stay describe the same behaviour, compare their text as well as their flags. Settle a difference from the code
     and correct the wrong one, there too.
   - **No change is a valid result** of this step, when all your entries are in the catalogue already. Rewording one that is already true
     is not a change.
6. **Mark and flag** each entry as the legend says. Then compare the flagged entries with the unflagged ones that end the same way, such as
   a page that goes on showing "ready" or a failure that only the Tasks page shows: the same outcome gets the same flag. Create [the category's file](#a-categorys-file) if it has none, and set the category's "Last checked" in `docs/scenarios.md` to the subject's short SHA and today's date, as ``_Last checked: `<short sha>` (<YYYY-MM-DD>)._`` Then
   `python3 -I .agents/skills/scenario-catalog/scripts/check_catalog.py --number` [numbers](#numbers) the new entries and has to report no problems.
7. **Step back.** Report as suggestions only, and leave out when there are none: a scope or heading that didn't fit, a category too big
   to read and enumerate well in one run or too small for one of its own, entries that would be found better elsewhere, or a marker
   when several entries fit none.

## What counts as a scenario

Anything that happens to something Sage manages or shows. The list below is a start, not a limit: add what the code shows.

- **What a user does,** in the UI or through the API: each action, its options and variants, the normal way and each refusal.
  Also asking twice, asking for something else meanwhile, two pages or people at once, undoing it, and leaving the page.
- **What Sage does by a schedule or at its start,** also when there is nothing to do and when a time was missed.
- **What Sage does by itself after it noticed something:** recovery, corrections, repairs, retries, follow-ups of other work, and
  cleanup of what is left over.
- **What happens outside Sage:** a worker, its Docker, disk, memory, clock or network; the tailnet; Cloudflare, S3, a registry, a Git
  host, Let's Encrypt, GitHub and the notification channel being slow, unavailable, refusing or changing; and what someone
  changes by hand on a worker, in Cloudflare or in S3.
- **What an application does itself:** it crashes, ends, hangs, turns unhealthy, starts or stops slowly, runs out of memory, listens
  elsewhere, or keeps data where it doesn't last.
- **Time and limits:** timeouts, retention, expiry, sizes, counts and capacity that run out, waiting behind other work, and Sage or a
  worker being away for minutes, days or weeks.
- **Sage's own life:** the first start, a restart, a kill, a pause, changed environment variables, an upgrade, going back to an earlier
  version, lost data, and a second Sage beside it.
- **What doesn't happen** though a user may expect it: nothing is restarted, retried, told, updated or cleaned up.

## What can go wrong

Cross each thing that starts work with each of these, at every stage of it (asked, waiting, before, during and after its effect, and
as it is recorded):

- a command fails, or takes too long;
- the connection to the worker is lost, briefly or for long; its reports stop while SSH works, and the reverse;
- Sage stops cleanly, or is killed;
- the worker reboots, or its Docker restarts or hangs;
- another request or a scheduled job arrives meanwhile;
- the settings, or what it works on, are changed or deleted meanwhile;
- S3, Cloudflare, a registry or another service is unavailable;
- a disk is full: the worker's, or Sage's own;
- a record or file is missing, unreadable or changed by hand;
- two of these together, where the result differs.

## What an entry says

One to three short sentences in plain words, with no function names in them:

- what starts it, and what happens to the application or the thing acted on;
- what the user sees: status words as the page shows them, notice, history, or nothing;
- what Sage does next by itself, and whether it ever gives up;
- what the user must do.

**When any of the four differs, it is a scenario or variant of its own. Wording alone is no difference:** situations that end in the same status, tell the
user in the same place and leave the same to do are one entry, which names the situations and quotes a message only where it helps to
recognise it. So the refusals of one request are usually one entry, and what a page shows or disables belongs to the entry of the action or state
it is about.

End with where it is decided, as `path:function` for Python and the path alone otherwise, never a line number. Add "(not verified)"
where you inferred it.

## Flags

The catalogue describes behaviour; the [patterns](../../../docs/backend.md#recovery) say what behaviour is wanted, and ⚠️ with a
pattern's number marks where the two differ. ⚠️0 marks harm that must never happen (level 1 of "How much a failure deserves" in
[AGENTS.md](../../../AGENTS.md#core-context-to-preserve)) and that no pattern names. Judge every entry by both, also one that
works as designed. A false state or result is one the user would act on wrongly, such as a container shown as running that isn't
or a failed action shown as done; an imprecise reason or label is none. Any other flag that can't name a pattern is wrong: leave
it out, and name the entry in the hand-off if its outcome still seems wrong. Housekeeping that failed and is tried again at its next
trigger, such as a daily cleanup, gets no ⚠️7; one the user asked for does. A flag stays until the code or the pattern changes: no difference is marked as accepted.

Judge the ending (✅ ⏳ ❌) of the operation itself, not only of the application. The user reviews the result before committing it.

## Hand-off

Reply with what changed (added, corrected, removed, or no change) with the number of entries before and after, the flagged entries
and others most worth knowing, by their numbers, what was moved or corrected in other categories, what was covered least, and any suggestions about the categories. For a categories run, reply with the
categories, their scopes and number of starts, and the closest calls. Then ask which suggestions to take up.

## Refine this skill

In a session of its own, never during a run.

New routes, jobs, tasks and files need no edit here: the scripts read them from the code, and a categories run places them. These do:

- **A new way to start work,** other than a changing route in `app/routes/` or `app/api*.py`, the scheduler's `_JOBS` and `_AT_STARTUP`,
  `REQUESTS` or `TASK_NAMES`: `list_starts.py`. Without it, `--missing` can't tell that a start was left out. It stops with an error when one
  of these four lists is gone from its file.
- **An outside service:** [What counts as a scenario](#what-counts-as-a-scenario) and [What can go wrong](#what-can-go-wrong), which name them.
- **Code that queues work outside `app/services/manager/`:** `check_catalog.py`, which looks only there for files that no entry names.
- **A changed mark in the legend,** or a moved list of behaviour patterns: `check_catalog.py`, which checks the entries and the legend by them.

Validate the frontmatter, the links and both scripts after any edit.
