"""What changed in some files since a review of them, for the skills that record one by its commit and date."""
import subprocess
from pathlib import Path


def output(*command: str) -> str | None:
  """What the command prints, or None when it fails."""
  result = subprocess.run(command, capture_output=True, text=True)
  return result.stdout if result.returncode == 0 else None


def changed(files: list[str], commit: str, date: str) -> str:
  """The lines changed in the files since the commit or, where this clone doesn't have it, since the last one before its date."""
  base, since = commit, ""
  if output("git", "cat-file", "-e", f"{commit}^{{commit}}") is None:
    base = (output("git", "rev-list", "-1", f"--before={date}T00:00:00", "HEAD") or "").strip()
    since = f" since the last commit before {date}, as {commit} isn't in this clone"
  diff = output("git", "diff", "--numstat", base, "--", *files) if base else None
  if diff is None:
    return "changes unknown"
  counts = [line.split("\t")[:2] for line in diff.splitlines()]
  new = (output("git", "ls-files", "--others", "--exclude-standard", "--", *files) or "").splitlines()
  counts += [(len(Path(path).read_bytes().splitlines()), 0) for path in new]
  if not counts:
    return f"unchanged{since}"
  added, removed = (sum(int(count[side]) for count in counts if count[side] != "-") for side in (0, 1))
  return f"+{added} −{removed} lines in {len(counts)} file(s){since}"
