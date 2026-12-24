"""Checks docs/scenarios.md and the category files it links: each category's scope and "Last checked", each entry's markers, that
the files and functions it names still exist, and that the legend names the behaviour patterns as AGENTS.md and docs/backend.md do.

Usage, from the repo root: python3 -I .agents/skills/scenario-catalog/scripts/check_catalog.py [index]
Prints each category's entries and when it was last checked, the counts and each problem; exits 1 when there is one."""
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


def entries(counts: Counter) -> int:
  return sum(counts[end] for end in "✅⏳❌")


def check_entries(path: Path, title: str, problems: list[str], defined: dict, seen: dict) -> Counter:
  """Checks one category's file and counts its markers."""
  counts = Counter()
  lines = path.read_text().splitlines()
  if lines[:1] != [f"# {title}"]:
    problems.append(f"{path}:1: its title isn't the category's, {title}")
  for number, line in enumerate(lines, 1):
    where = f"{path}:{number}"
    if not re.match(r"\s*- ", line):
      continue
    entry = ENTRY.match(line)
    if entry is None or bool(entry["indent"]) == bool(entry["start"]):
      problems.append(f"{where}: markers: a main entry has a start and an end, a variant only an end, and ⚠️ the number of its pattern, or 0")
      continue
    counts.update([entry["end"], *filter(None, [entry["start"]]), *entry["flags"].split()])
    text = line[entry.end() - 1:]
    if text in seen:
      problems.append(f"{where}: the same text as {seen[text]}")
    seen[text] = where
    for source, name in REFERENCE.findall(line):
      if not Path(source).exists():
        problems.append(f"{where}: {source} is gone")
      elif name and name not in defined.setdefault(source, names(Path(source))):
        problems.append(f"{where}: {source} has no {name}")
  return counts


def main():
  index = Path(sys.argv[1] if len(sys.argv) > 1 else "docs/scenarios.md")
  problems, total, defined, seen, linked = [], Counter(), {}, {}, set()
  lines = index.read_text().splitlines()
  first = next((number for number, line in enumerate(lines) if line.startswith("## ")), len(lines))
  for number, line in enumerate(lines[first:], first + 1):
    if re.match(r"\s*- ", line):
      problems.append(f"{index}:{number}: an entry belongs in its category's file")
    if not line.startswith("### "):
      continue
    heading = re.fullmatch(r"### (?:\[(?P<linked>.+)\]\((?P<file>.+)\)|(?P<plain>.+))", line)
    title = heading["linked"] or heading["plain"]
    block = re.fullmatch(r"\n_.+_\n_Last checked: (never|`[0-9a-f]{7,40}`)\._", "\n".join(lines[number:number + 3]))
    if block is None:
      problems.append(f"{index}:{number}: {title} needs its scope and when it was last checked, each a line in _italics_")
    if heading["file"] is None:
      if block and block[1] != "never":
        problems.append(f"{index}:{number}: {title} was checked but links no file")
      print(f"{title}: 0 entries, last checked {block[1] if block else '?'}")
      continue
    path = index.parent / heading["file"]
    linked.add(path)
    if not path.exists():
      problems.append(f"{index}:{number}: {path} is missing")
      continue
    counts = check_entries(path, title, problems, defined, seen)
    total.update(counts)
    print(f"{title}: {entries(counts)} entries, last checked {block[1] if block else '?'}")
  problems += [f"{path}: no category links it" for path in sorted(index.with_suffix("").glob("*.md")) if path not in linked]
  legend = patterns(index.read_text(), "**Flags**", r"^  - ⚠️(\d) (.+)$")
  for path, start in (("AGENTS.md", "**Behaviour patterns**"), ("docs/backend.md", "## Recovery")):
    if patterns(Path(path).read_text(), start, r"^ *(\d)\. \*\*(.+?)\*\*") != legend:
      problems.append(f"legend: its patterns differ from {path}")
  print(entries(total), "entries:", ", ".join(f"{marker} {count}" for marker, count in total.most_common()))
  print("\n".join(problems) or "No problems.")
  sys.exit(bool(problems))


main()
