"""What Traefik can read in a routing file."""
import re

# Traefik runs a file as a Go template, where `{{` starts code, then reads it as YAML, whose escapes for a character
# past U+FFFF are not JSON's.
UNREADABLE = re.compile(r"\{\{|[^\t\n -~]")


def unreadable(text: str) -> str | None:
  """The first thing in `text` that a routing file can't hold: a `{{`, or a character that isn't plain ASCII. One such
  file stops Traefik from loading any other."""
  match = UNREADABLE.search(text)
  return match[0] if match else None
