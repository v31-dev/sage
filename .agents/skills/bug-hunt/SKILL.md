---
name: bug-hunt
description: "Use only when the user explicitly invokes bug-hunt. Run scenario-catalog, sage-engine-review and audit-codebase over all of Sage, each run in a thread of its own and spread over the available agents, then collate the results with the user."
---

# Bug Hunt

Run only when the user explicitly invokes this skill, as `/bug-hunt [gap] [instructions]`.

- **Gap,** such as `20min`: the time from the end of an agent's run to the start of its next, 30 minutes unless given.
- **Instructions:** what differs in this hunt, in the user's words, such as "skip the scenario catalog", "only audit app" or "don't use Codex".
  A skill that is left out loses its planning run too. The user may also name threads with [earlier runs](#earlier-runs) to use.

This session starts and follows every run itself, with no coordinators between, and only orchestrates. The runs do the reviewing, each in a
thread of its own, and their results are read once all are done. Until then, don't open their reports or changes, and don't weigh, verify or
act on a finding: that fills the context the collation needs.

## Environment

The hunt runs in [T3 Code](#t3-code) only. Without its `t3_thread_launch` and `schedule_task` tools, say so and stop: run nothing, here or in
subagents.

## Runs

| Order | Skill | Planning run | Then a run for each |
| --- | --- | --- | --- |
| 1 | `scenario-catalog` | `categories` | `###` heading of `docs/scenarios.md`, by its title without the link |
| 2 | `sage-engine-review` | `areas` | `###` heading of `.agents/skills/sage-engine-review/areas.md` |
| 3 | `audit-codebase` | none | line that the command under `Modes` in its `SKILL.md` prints |

A run's prompt is the skill's command with that one name, exactly as written there, and nothing else.

Runs of different skills can overlap: none reads what another writes. `audit-codebase` runs can overlap with each other too, since they
write only to their own run directory. Two `scenario-catalog` runs can't (a run may also change another category's file), and two
`sage-engine-review` runs can't (each updates `areas.md`).

### Earlier runs

A thread the user names may be a run itself, or have started runs, as another hunt does. Read only enough of it to find the runs of the skill it
is named for: the name, thread, agent and commit of each, and whether it finished. Don't message, change or settle these threads.

- A finished run counts as done: list it in the log as `earlier`, and collate it with the others. A skill with earlier runs gets no planning run.
- Names in the skill's list that have no finished run are run in this hunt, unless the user said to skip the rest.
- If the thread has no runs of that skill, or it isn't clear which skill is meant, ask before starting anything.

## Start

1. **Check that no other hunt is active:** no enabled scheduled task and no running thread for one of the three skills. If there is one, say
   which and stop.
2. **Agents:** those under Client Models in the memory repo's `README.md` ([Agent Memory](../../../AGENTS.md#agent-memory)), each with the model
   and effort given there. Use no others. Refresh the [usage limits](#t3-code) and check them all:
   ```bash
   python3 -I .agents/skills/bug-hunt/scripts/check_agents.py <agent> <agent> <agent>
   ```
   - `run`: it can take a run.
   - `wait <time>`: it can't before then.
   - `out <reason>`: it is out of the hunt, until the user says otherwise. Never guess a limit that the script can't read or finds too old.
3. **Log:** create `<session scratchpad>/bug-hunt-<short-sha>-<YYYYMMDD>.md` with the gap, the agents with their models, efforts and states, and a
   table `# | Run | Agent | Commit | Thread | Limits before | Limits after | Time | Tokens | Status`. It is what the hunt continues from after a
   context compaction, so update it at every step.
4. **Planning runs,** of the skills that need one: start `categories` and `areas` at the same time on two agents that can run. With only one, start `areas` as soon as
   `categories` has ended, without the gap. With none, schedule them for the earliest reset, or stop if all are out.
5. **First reply:**
   - the planning threads, which agent runs each, and that whatever they propose is settled by the user there;
   - a table of the agents: model, effort, 5-hour and weekly use, and whether each is in, waits (until when, in local time) or is out (why);
   - the number of runs as the files are now, for each skill and in all, and that the planning runs can change it;
   - what is left out by the user's instructions, and the earlier runs used: how many of each skill, at which commit, and whether `app/` or `ui/`
     changed since;
   - the gap, the commit, the uncommitted files, and the log's path;
   - what the hunt needs until it ends: the code left unchanged, no other sessions, permission prompts of runs answered, and the computer kept
     awake, also in the gaps;
   - that the gap, the order and the agents can be changed here at any time.
6. **When the planning runs have ended,** or at once without any: if one proposes changes, wait until the user says here that they are settled. Then settle their threads, list
   the runs in the log from the files as they are now, and tell the user their number. Give every agent its [first run](#each-run) at once.

## Each run

Each agent has its own cycle: a run, the gap, the next run. It never has two runs at once. When its turn comes:

1. **Check it:** refresh the usage limits and run `check_agents.py` for this agent.
   - `run`: go on.
   - `wait <time>`: schedule its turn for a minute after that time.
   - `out <reason>`: log it and tell the user. The others go on.
2. **Take a run:** the first in the list that isn't done and can run alongside what is already in progress (`audit-codebase` always can;
   `scenario-catalog` and `sage-engine-review` need no other run of the same skill in progress). If there is none now, the agent takes its
   turn when a run in progress ends.
3. **Launch** the thread, log it with the current short SHA and the agent's limits that the script printed, and end the turn.
4. **When it ends,** read only the start of its last message, enough to tell whether it finished. Its closing question, about what to promote or
   take up, is part of finishing: leave it unanswered.
   - **Finished:** log it and settle the thread.
   - **Failed, or stopped before its hand-off:** log why in a few words and leave the thread open. Don't repeat it. After two in a row of the same
     agent, that agent is out.
5. **Schedule the agent's next turn** for the gap after its run ended, while runs are left that nobody has taken. Give a turn also to an agent
   that waited for this run to end.
6. **Report the run.** Refresh the limits and run `check_agents.py` for those of the agent after it, and get its time and tokens with
   `python3 -I .agents/skills/bug-hunt/scripts/run_report.py <thread id>`. Log them, and reply with nothing but this:

   ```
   **Run <n>/<total> <done or failed: why>:** <thread link>
   - **Agent:** <agent, model and effort>, <time>
   - **Tokens:** <in> in (<cached> cached), <out> out, context <percent> full at the end
   - **Limits:** 5-hour <before> → <after>, weekly <before> → <after>
   - **Progress:** <n> done (<n> earlier), <n> failed, <n> in progress, <n> left, about <time> to go
   - **Next:** <each agent: the run it has in progress, or its next turn in local time, or why it is out>
   ```

   - The time to go is the average run so far plus the gap, times the number of runs left, divided by the agents that aren't out. It leaves out
     waits for limits.
   - A limit whose reset time before the run lies before its end was reset meanwhile: say so instead of comparing.
   - What the scripts can't tell is "unknown", and "at least" stays before a token count they give so. T3 often has none for Antigravity. This never stops or delays the hunt: the agent's next check decides on the limits.

When no run is left or in progress, [collate](#collate). When runs are left and every agent is out, stop and tell the user why each one is.

## Messages during the hunt

The user can write here at any time. Do what they ask, note it in the log, and confirm it in one line with what runs next and when. Runs in
progress are left alone unless they ask to stop it.

- **Another gap:** it still counts from the end of each agent's last run. Move the scheduled turns, or take one at once if its time has passed.
  One that waits for a limit keeps its time.
- **Pause:** remove the scheduled turns and start nothing more. Runs in progress are still logged and reported when they end.
- **Continue,** also after the hunt stopped: go on from the log and give each agent without a run in progress its turn at once.
- **Skip a run or change the order:** change the log's list.
- **Leave out an agent or take one back:** change its state in the log. Remove its scheduled turn, or give it one at once.
- **Status:** the progress, the runs in progress and what is next for each agent.

## Collate

1. Read each run's last message, and the report it names. For the scenario runs, read also what they changed in `docs/scenarios/`.
2. Give the user:
   - **Findings:** the major ones, worst first, with the same problem from several runs merged and each run linked. Major are P0 and P1 of the
     engine review, `bug` of the audit in `normal use` or `rare`, and ⚠️ entries of the catalogue that are new or tell of level 1 harm
     ([how much a failure deserves](../../../AGENTS.md#core-context-to-preserve)). What takes extraordinary circumstances, such as two
     faults together or a hand-made request, isn't major, whatever its class. Give only the number of the others.
   - **Skills:** every suggestion, discrepancy or script failure that a run reported about its skill.
   - **Coverage:** runs that failed or were skipped, what the runs say they didn't cover, and whether the code changed between them, earlier
     runs included. A finding of an older commit may be fixed already.
   - **Cost:** the time and tokens of each agent, from `run_report.py` with the ids of this hunt's threads.
3. Then go through the findings with the user, one at a time. Check each against the code before proposing anything. Nothing goes to the tracker
   and no code changes until the user agrees.

## T3 Code

- **Launch:** `t3_thread_launch` with `workspaceStrategy` `root`, `notifyOnCompletion` true, the title `Bug hunt <n>/<total>: <skill> <name>`, with its number in the list (`Bug hunt: <skill> <mode>`
  for a planning run) and the agent's model and effort in `modelSelection`. `orchestrator_capabilities` gives the ids of the models and of the
  effort option, whose name differs by agent. Always set it, since defaults differ too.
- **Instance ids:** `claudeAgent` for Claude Code, `codex` for Codex and `antigravity` for Antigravity.
- **Command:** `/<skill> <name>`, but `$<skill> <name>` for Codex.
- **Wait:** end the turn; the end of a run wakes this thread. Don't poll.
- **Schedule:** `schedule_task`, type `once`, with `bindToCurrentThread` true, the title `Bug hunt: next turn of <agent>` and the prompt
  "It is the turn of <agent> in the bug hunt: go on as `Each run` in .agents/skills/bug-hunt/SKILL.md says. Log: <absolute path>". Each agent has
  at most one.
  To move or change it, call it again with its `scheduledTaskId`; `delete_scheduled_task` removes it.
- **Read and settle:** `t3_thread_read` with a small `limit` and `maxCharsPerItem`, and `t3_thread_organize`.
- **Usage limits:** no tool gives them. `check_agents.py` reads them from T3's own cache, `~/.t3/caches/<instance id>.json`. An agent can't run at 75%
  used, or with a reading over an hour old. T3 may leave them that old while nobody uses it, so refresh them first with
  `orchestrator_capabilities` and `refresh` true. It keeps an Antigravity reading of the last five minutes.

## Refine this skill

In a session of its own, never during a hunt.

- **Another environment:** name it under [Environment](#environment) and give it a section like [T3 Code](#t3-code).
- **Another agent:** its instance id under [T3 Code](#t3-code), and its command if it differs.
- **Another skill to run,** or one whose modes or list of names changed: the table under [Runs](#runs).
- **The limit, or T3's cache format:** `MAX_USED`, `MAX_AGE` and the fields read in `check_agents.py`.
- **T3's database format:** the tables and fields read in `run_report.py`. It reads them for the report only.

Validate the frontmatter, the links and the scripts after any edit.
