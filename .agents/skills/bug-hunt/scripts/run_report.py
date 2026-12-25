"""Report the time and tokens of finished runs from T3 Code's database, read-only.

    run_report.py THREAD_ID...

Prints a line for each thread, and with several also the totals of each agent. What T3 doesn't have is `unknown`.
"""
import json
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

DATABASE = Path.home() / '.t3/userdata/statev2.sqlite'
TABLE = 'orchestration_v2_projection_'


def rows(connection: sqlite3.Connection, table: str, thread: str) -> list[dict]:
    found = connection.execute(f'SELECT payload_json FROM {TABLE}{table} WHERE thread_id = ?', (thread,))
    return [json.loads(payload) for payload, in found]


def duration(runs: list[dict]) -> timedelta:
    return sum((datetime.fromisoformat(r['completedAt']) - datetime.fromisoformat(r['startedAt']) for r in runs), timedelta())


def tokens(turns: list[dict]) -> tuple[bool, int, int, int]:
    """Whether every turn is counted in full, then the input, cached input and output of those that T3 has."""
    used = [t.get('turnTokenUsage') or {} for t in turns]
    known = [u for u in used if 'inputTokens' in u]
    if not known:
        raise ValueError('no token counts')
    complete = all(u.get('usageStatus') == 'complete' for u in used)
    return complete, *(sum(u[key] for u in known) for key in ('inputTokens', 'cachedInputTokens', 'outputTokens'))


def context(turns: list[dict], threads: list[dict]) -> str:
    """How full the context was at the end: in the last turn, or for Antigravity in its thread."""
    last = max(turns, key=lambda t: t['ordinal'])
    usage = last.get('tokenUsage') or threads[-1]['contextUsage']
    return f'{usage["usedTokens"] / usage["maxTokens"]:.0%}'


def attempt(read, *args):
    try:
        return read(*args)
    except (sqlite3.Error, ValueError, KeyError, TypeError, IndexError):
        return None


def show_time(time: timedelta | None) -> str:
    if time is None:
        return 'time unknown'
    minutes, seconds = divmod(round(time.total_seconds()), 60)
    return f'{minutes}m {seconds:02}s'


def show_tokens(used: tuple[bool, int, int, int] | None) -> str:
    if used is None:
        return 'tokens unknown'
    complete, sent, cached, received = used
    return f'{"" if complete else "at least "}{sent:,} tokens in ({cached:,} cached), {received:,} out'


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    try:
        connection = sqlite3.connect(f'{DATABASE.as_uri()}?mode=ro', uri=True, timeout=10)
    except sqlite3.Error as error:
        sys.exit(f"can't open T3's database: {error}")
    totals = defaultdict(list)
    for thread in sys.argv[1:]:
        runs = attempt(rows, connection, 'runs', thread) or []
        turns = attempt(rows, connection, 'provider_turns', thread) or []
        threads = attempt(rows, connection, 'provider_threads', thread) or []
        agent = runs[0].get('providerInstanceId', 'unknown') if runs else 'unknown'
        time = attempt(duration, runs) if runs else None
        used = attempt(tokens, turns)
        totals[agent].append((time, used))
        full = attempt(context, turns, threads) or 'unknown'
        print(f'{thread}: {agent}, {show_time(time)}, {show_tokens(used)}, context at the end {full}')
    if len(sys.argv) > 2:
        for agent, found in totals.items():
            times = [time for time, _ in found if time is not None]
            used = [tokens for _, tokens in found if tokens is not None]
            complete = len(used) == len(found) and all(u[0] for u in used)
            total = (complete, *(sum(u[i] for u in used) for i in (1, 2, 3))) if used else None
            print(f'total {agent}: {len(found)} runs, {show_time(sum(times, timedelta()))}, {show_tokens(total)}')


if __name__ == '__main__':
    main()
