"""KEY=VALUE text (an env, build args, build secrets), read as python-dotenv reads a `.env` file, less its `${…}`
expansion. Its `parse_stream` is used because `dotenv_values` skips a line it can't read."""
import io
import re

from dotenv.parser import Binding, parse_stream

KEY = r"[A-Za-z_][A-Za-z0-9_]*"
LINE_BREAK = re.compile(r"\r\n|\r|\n")

type Pairs = tuple[tuple[str, str], ...]


def _blank_lines(content: str) -> int:
  """How many line breaks `content` starts with, spaces between them included."""
  return len(LINE_BREAK.findall(content[:len(content) - len(content.lstrip())]))


def _bindings(text: str) -> list[tuple[int, Binding]]:
  """What dotenv reads in `text`, each with the line it starts on. dotenv counts the blank lines above it as its own."""
  return [(binding.original.line + _blank_lines(binding.original.string), binding) for binding in parse_stream(io.StringIO(text))]


def _is_pair(binding: Binding) -> bool:
  return (binding.key is not None and binding.value is not None and "\x00" not in binding.value
          and re.fullmatch(KEY, binding.key) is not None)


def _is_blank(binding: Binding) -> bool:
  """Whether it is a comment or blank lines."""
  return binding.key is None and not binding.error


def parse_env(text: str) -> tuple[Pairs, tuple[int, ...]]:
  """The keys and values in `text`, in order, and the lines that can't be read."""
  bindings = _bindings(text)
  return (tuple((binding.key, binding.value) for _, binding in bindings if _is_pair(binding)),
          tuple(line for line, binding in bindings if not _is_pair(binding) and not _is_blank(binding)))


def keys_only(text: str | None) -> str | None:
  """The text with every value left out (`KEY=`), an inline comment going with its value; comment and blank lines kept,
  and what can't be read dropped."""
  if text is None:
    return None
  lines = []
  for _, binding in _bindings(text):
    content = binding.original.string
    if _is_blank(binding):
      lines += LINE_BREAK.split(content.rstrip()) if content.strip() else []
      continue
    lines += [""] * _blank_lines(content)
    if _is_pair(binding):
      lines.append(f"{binding.key}=")
  return "\n".join(lines)


def validate_env(text: str | None, field_name: str = "Value"):
  if text is None:
    return
  if not isinstance(text, str):
    raise ValueError(f"{field_name} must be text.")
  _, unreadable = parse_env(text)
  if unreadable:
    line = LINE_BREAK.split(text)[unreadable[0] - 1]
    raise ValueError(f"{field_name} must contain KEY=value lines with every quote closed, invalid line {unreadable[0]}: {line!r}")
