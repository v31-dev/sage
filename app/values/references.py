"""References to env values by level, `${global.KEY}`, `${project.KEY}` and `${app.KEY}`, the level's name in any case.
Any other `${…}` is plain text, so shell, Compose and config syntaxes pass through.

A level's values map each key to its value and the references in it that weren't set, which count only where the key
is used."""
import re

from values.key_values import KEY, strip_env_comment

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


def fill_lines(text: str, levels: dict[str, Values], where: str,
               own: str | None = None) -> tuple[str, Values, tuple[str, ...]]:
  """`text`, KEY=VALUE lines, with the references in each value filled (comments left as they are), its values by key
  (unquoted), and the references that weren't filled. With `own`, a level's name, a line may refer to the lines above
  it as that level, so a reference to the same or a later line is missing."""
  values: Values = {}
  lines, missing = [], []
  for line in text.splitlines():
    kept = strip_env_comment(line)
    key, separator, value = kept.partition("=")
    if not separator:
      lines.append(line)
      continue
    value, unset = fill(value, {**levels, own: values} if own else levels, where)
    lines.append(f"{key}={value}{line[len(kept):]}")
    missing.extend(unset)
    value = value.strip()
    values[key.strip()] = (value[1:-1] if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"" else value,
                           unset)
  return "\n".join(lines) + ("\n" if text.endswith("\n") else ""), values, tuple(dict.fromkeys(missing))
