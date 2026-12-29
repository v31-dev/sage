"""References to env values by level, `${global.KEY}`, `${project.KEY}` and `${app.KEY}`, the level's name in any case.
Any other `${…}` is plain text, so shell, Compose and config syntaxes pass through.

A level's values map each key to its value and the references in it that weren't set, which count only where the key
is used."""
import re
from typing import NamedTuple

from values.key_values import KEY, parse_env

LEVELS = ("global", "project", "app")
REFERENCE = re.compile(rf"\$\{{((?i:{'|'.join(LEVELS)}))\.({KEY})\}}")

type Values = dict[str, tuple[str, tuple[str, ...]]]


def fill(text: str, levels: dict[str, Values], where: str) -> tuple[str, tuple[str, ...]]:
  """`text` with each reference filled from `levels`, and the references that weren't: one to a key its level doesn't
  have, or to a level not in `levels`, named with `where` and left as it is, and those in the values used."""
  missing: list[str] = []

  def value(match: re.Match) -> str:
    found = levels.get(match[1].lower(), {}).get(match[2])
    if found is None:
      missing.append(f"{match[0]} in {where}")
      return match[0]
    missing.extend(found[1])
    return found[0]
  return REFERENCE.sub(value, text), tuple(dict.fromkeys(missing))


class FilledEnv(NamedTuple):
  """The values by key, the references in them that weren't filled, and the lines that can't be read, both named with
  the text they are in."""
  values: Values
  missing: tuple[str, ...]
  unreadable: tuple[str, ...]


def fill_env(text: str, levels: dict[str, Values], where: str, own: str | None = None) -> FilledEnv:
  """KEY=VALUE text with the references in each value filled. The text is parsed first, so what a reference gives is
  never read as syntax. With `own`, a level's name, a value may refer to the keys above it as that level, so a reference
  to the same or a later key is missing."""
  pairs, unreadable = parse_env(text)
  values: Values = {}
  missing: list[str] = []
  for key, value in pairs:
    value, unset = fill(value, {**levels, own: values} if own else levels, where)
    values[key] = (value, unset)
    missing.extend(unset)
  return FilledEnv(values, tuple(dict.fromkeys(missing)), tuple(f"line {line} of {where}" for line in unreadable))


def env_levels(env: str, project_env: str, global_env: str) -> tuple[dict[str, Values], FilledEnv]:
  """The values of every level by its name, and the application's env: the global env's values are filled from those
  above them, the project's env's from the global env and its own above, and the application's env's from both and its
  own above."""
  global_values = fill_env(global_env, {}, "the global environment", own="global").values
  project_values = fill_env(project_env, {"global": global_values}, "the project's environment", own="project").values
  levels = {"global": global_values, "project": project_values}
  application = fill_env(env, levels, "Environment variables", own="app")
  return {**levels, "app": application.values}, application
