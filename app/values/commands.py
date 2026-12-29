"""The rules of an application's command and its health check's, checked at a save and before a Deploy."""
import re
import shlex

# What JSON escapes as two halves, which Compose's YAML parser refuses.
_EMOJI = re.compile("[\ud800-\udfff\U00010000-\U0010ffff]")


def refuse_emoji(text: str, what: str):
  if found := _EMOJI.search(text):
    raise ValueError(f"{what} can't contain an emoji: {found[0]!r}.")


def validate_command(command: str | None) -> str | None:
  """An application's command, checked as `shlex.split` splits it for Compose's exec form."""
  if command is None:
    return None
  if not isinstance(command, str):
    raise ValueError("Command must be text.")
  if "\x00" in command:
    raise ValueError("Command can't contain a NUL character.")
  refuse_emoji(command, "Command")
  if command.strip():
    try:
      shlex.split(command)
    except ValueError as error:
      raise ValueError(f"Invalid command: {error}.") from error
  return command
