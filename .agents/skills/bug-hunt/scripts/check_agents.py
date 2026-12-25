"""Tell which agents can take a run, from T3 Code's last known usage limits.

    check_agents.py AGENT...

Agents are T3 provider instance ids. Prints a line for each, which starts with one of:
    <agent>: run              under its limits
    <agent>: wait <UTC time>  at its 5-hour limit, which resets then
    <agent>: out <reason>     at its weekly limit, unavailable, or without a current reading
"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

CACHES = Path.home() / '.t3/caches'
MAX_USED = 75
MAX_AGE = timedelta(hours=1)
# Antigravity's limits for models other than Gemini
OTHER_MODELS = '3p-'


def parse(time: str) -> datetime:
    return datetime.fromisoformat(time.replace('Z', '+00:00'))


def reached(windows: list[dict], kind: str, now: datetime) -> list[datetime]:
    """Reset times of the limits of this kind that are used up to MAX_USED."""
    windows = [w for w in windows if w['kind'] == kind and not w['id'].startswith(OTHER_MODELS)]
    if not windows:
        raise ValueError(f'no {kind} limit')
    resets = [parse(w['resetsAt']) for w in windows if w['usedPercent'] >= MAX_USED]
    return [reset for reset in resets if reset > now]


def check(agent: str, now: datetime) -> str:
    try:
        cache = json.loads((CACHES / f'{agent}.json').read_text())
        if not cache['enabled'] or cache['status'] != 'ready':
            return f'out unavailable ({cache["status"]})'
        limits = cache['usageLimits']
        weekly = reached(limits['windows'], 'weekly', now)
        session = reached(limits['windows'], 'session', now)
        used = ', '.join(f'{w["label"]} {w["usedPercent"]}% (resets {w.get("resetsAt", "unknown")})' for w in limits['windows'])
        used += f', checked {limits["checkedAt"]}'
        if now - parse(limits['checkedAt']) > MAX_AGE:
            return f'out reading too old; {used}'
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        return f'out no usage limits: {error!r}'
    if weekly:
        return f'out weekly limit; {used}'
    if session:
        return f'wait {max(session):%Y-%m-%dT%H:%M:%SZ}; {used}'
    return f'run; {used}'


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    now = datetime.now(timezone.utc)
    for agent in sys.argv[1:]:
        print(f'{agent}: {check(agent, now)}')


if __name__ == '__main__':
    main()
