"""Lists the engine's areas from areas.md: when each was last reviewed and what changed in its files since, with the files that an
area should name and none does. Checks an `areas` run's plan against the inventory.

Usage, from the repo root: python3 -I .agents/skills/sage-engine-review/scripts/areas.py [--missing PLAN]
With --missing, prints the inventory entries that aren't in exactly one `## ` section of the plan, and those the plan names that aren't
in the inventory. Exits 1 when there is any problem."""
import re
import sys
from collections import Counter
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL.parent / "shared"))
from changed_since import changed, output  # noqa: E402

# Every file in these belongs to an area: the services and routes write state, and the templates are what a worker gets.
OWNED = ("app/services", "app/routes", "app/templates")
AREA = re.compile(r"\n_(?P<scope>.+)_\n_Files: (?P<files>.+)\._\n"
                  r"_Last reviewed: (?P<last>never|`(?P<commit>[0-9a-f]{7,40})` \((?P<date>\d{4}-\d\d-\d\d)\))\._")


def inventory() -> set[str]:
  """The id, `path:function`, of each entry of the engine inventory, a nested function's being that of the one around it."""
  text = output(sys.executable, "-I", str(SKILL / "scripts/engine_inventory.py"), "app")
  found = {f"app/{path}:{name}" for path, name in re.findall(r"^(\S+\.py):\d+  (\w+(?:\.\w+)*)", text or "", re.MULTILINE)}
  return found or sys.exit("engine_inventory.py lists nothing: fix it first.")


def missing(plan: Path) -> list[str]:
  known = inventory()
  sections = re.split(r"^## ", plan.read_text(), flags=re.MULTILINE)[1:]
  named = Counter(entry for section in sections for entry in set(re.findall(r"app/[\w/]+\.py:\w+(?:\.\w+)*", section)))
  return ([f"{entry}: in {named[entry] or 'no'} area{'s' if named[entry] else ''}" for entry in sorted(known) if named[entry] != 1]
          + [f"{entry}: not in the inventory" for entry in sorted(named.keys() - known)])


def listed() -> list[str]:
  path = SKILL / "areas.md"
  if not path.exists():
    return ["No areas.md yet: run the areas mode first."]
  problems, covered = [], []
  for block in re.split(r"^### ", path.read_text(), flags=re.MULTILINE)[1:]:
    title, _, rest = block.partition("\n")
    area = AREA.match(rest)
    if area is None:
      problems.append(f"{title}: needs its scope, its files and when it was last reviewed, as SKILL.md shows them")
      continue
    files = re.findall(r"`([^`]+)`", area["files"])
    covered += files
    problems += [f"{title}: {file} is gone" for file in files if not Path(file).exists()]
    since = f": {changed(files, area['commit'], area['date'])}" if area["commit"] else ""
    print(f"{title}, last reviewed {area['last']}{since}")
  owned = (output("git", "ls-files", "--cached", "--others", "--exclude-standard", "--", *OWNED) or "").splitlines()
  owned = {file for file in owned if Path(file).exists() and Path(file).stat().st_size}
  for file in sorted(owned | {entry.partition(":")[0] for entry in inventory()}):
    if not any(file == name or name.endswith("/") and file.startswith(name) for name in covered):
      problems.append(f"{file}: no area names it")
  return problems


def main():
  problems = missing(Path(sys.argv[2])) if sys.argv[1:2] == ["--missing"] else listed()
  print("\n".join(problems) or "No problems.")
  sys.exit(bool(problems))


main()
