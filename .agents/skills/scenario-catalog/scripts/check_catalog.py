"""Checks docs/scenarios.md: each category's scope and "Last checked", each entry's markers, that the files and functions it names still exist, and that its legend
names the behaviour patterns as AGENTS.md and docs/backend.md do.

Usage, from the repo root: python3 -I .agents/skills/scenario-catalog/scripts/check_catalog.py [catalogue]
Prints the counts and each problem; exits 1 when there is one."""
import ast
import re
import sys
from collections import Counter
from pathlib import Path

ENTRY = re.compile(r"(?P<indent>\s*)- (?:(?P<start>👤|🚀|⏰|🔧|⚡) )?(?P<end>✅|⏳|❌)(?P<flags>(?: (?:🔻|🗑️|⚠️[0-9]))*) (?!🔻|🗑|⚠)\S")
REFERENCE = re.compile(r"`((?:app|ui|docs)/[\w./-]+|README\.md)(?::(\w+))?`")


def names(path: Path) -> set[str]:
  """The functions, classes and assigned names a Python file defines."""
  found = set()
  for node in ast.walk(ast.parse(path.read_text())):
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
      found.add(node.name)
    elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
      found.add(node.id)
  return found


def patterns(text: str, start: str, line: str) -> list[tuple[str, str]]:
  """The numbered patterns after `start`, up to the next list or section, as (number, principle)."""
  found = []
  for number, principle in re.findall(line, text.partition(start)[2], re.MULTILINE):
    if int(number) != len(found) + 1:
      break
    found.append((number, principle.rstrip(".:")))
  return found


def main():
  catalogue = Path(sys.argv[1] if len(sys.argv) > 1 else "docs/scenarios.md")
  problems, counts, defined, seen = [], Counter(), {}, {}
  group, legend_ended = None, False
  lines = catalogue.read_text().splitlines()
  for number, line in enumerate(lines, 1):
    if line.startswith(("## ", "### ")):
      group, legend_ended = line if line.startswith("### ") else None, True
      if group and not re.fullmatch(r"\n_.+_\n_Last checked: (never|`[0-9a-f]{7,40}`)\._", "\n".join(lines[number:number + 3])):
        problems.append(f"{number}: {line[4:]} needs its scope and when it was last checked, each a line in _italics_")
    if not legend_ended or not re.match(r"\s*- ", line):
      continue
    if group is None:
      problems.append(f"{number}: an entry has to be under a ### heading")
      continue
    entry = ENTRY.match(line)
    if entry is None or bool(entry["indent"]) == bool(entry["start"]):
      problems.append(f"{number}: markers: a main entry has a start and an end, a variant only an end, and ⚠️ the number of its pattern, or 0")
      continue
    counts.update([entry["end"], *filter(None, [entry["start"]]), *entry["flags"].split()])
    text = line[entry.end() - 1:]
    if text in seen:
      problems.append(f"{number}: the same text as line {seen[text]}")
    seen[text] = number
    for path, name in REFERENCE.findall(line):
      if not Path(path).exists():
        problems.append(f"{number}: {path} is gone")
      elif name and name not in defined.setdefault(path, names(Path(path))):
        problems.append(f"{number}: {path} has no {name}")
  legend = patterns(catalogue.read_text(), "**Flags**", r"^  - ⚠️(\d) (.+)$")
  for path, start in (("AGENTS.md", "**Behaviour patterns**"), ("docs/backend.md", "## Recovery")):
    if patterns(Path(path).read_text(), start, r"^ *(\d)\. \*\*(.+?)\*\*") != legend:
      problems.append(f"legend: its patterns differ from {path}")
  print(sum(counts[end] for end in "✅⏳❌"), "entries:", ", ".join(f"{marker} {count}" for marker, count in counts.most_common()))
  print("\n".join(problems) or "No problems.")
  sys.exit(bool(problems))


main()
