"""Lists what can start work in Sage, read from the code: the routes that change something, the scheduled jobs, what runs
at startup and the queue's task names. A checklist for the enumeration, not all of it: events outside Sage aren't in the code.

Usage, from the repo root: python3 -I .agents/skills/scenario-catalog/scripts/list_starts.py [--missing PLAN [COVERAGE]]
Prints one start a line, its id first. With --missing, only those the plan doesn't name, or, given a coverage too, those the plan names
and the coverage doesn't; exits 1 when there are any."""
import ast
import re
import sys
from pathlib import Path

APP = Path("app")
CHANGES = ("post", "put", "patch", "delete")


def assigned(path: Path, name: str) -> ast.expr:
  """The value a module assigns to `name`."""
  for node in ast.parse(path.read_text()).body:
    targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
    if any(isinstance(target, ast.Name) and target.id == name for target in targets):
      return node.value
  sys.exit(f"{path} no longer assigns {name}: update this script.")


def routes():
  for path in [*sorted((APP / "routes").glob("*.py")), *sorted(APP.glob("api*.py"))]:
    for node in ast.walk(ast.parse(path.read_text())):
      if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        continue
      for call in node.decorator_list:
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr in CHANGES:
          where = call.args[0].value if call.args and isinstance(call.args[0], ast.Constant) else ""
          yield f"route:{path.stem}.{node.name}", f"{call.func.attr.upper()} {where}"


def jobs():
  path = APP / "scheduler.py"
  for job in assigned(path, "_JOBS").elts:
    yield f"job:{job.elts[0].id}", ast.unparse(job.elts[1])
  for job in assigned(path, "_AT_STARTUP").elts:
    yield f"startup:{job.id}", ""


def tasks():
  names = [ast.unparse(key).strip("'") for key in assigned(APP / "services/manager/lifecycle.py", "REQUESTS").keys]
  for group in assigned(APP / "services/manager/queue.py", "TASK_NAMES").values:
    for node in ast.walk(group.args[0]):
      if isinstance(node, ast.Tuple):
        names += [element.value for element in node.elts if isinstance(element, ast.Constant)]
      elif isinstance(node, ast.JoinedStr):
        names.append("".join(part.value if isinstance(part, ast.Constant) else "*" for part in node.values))
  for name in dict.fromkeys(names):
    yield f"task:{name}", ""


def named(start: str, text: str) -> bool:
  """Whether the text names the start, by its id or, where that ends in *, by a name it stands for."""
  return re.search(rf"(?<![\w:]){re.escape(start).replace(r'\*', r'[\w*]+')}(?![\w*])", text) is not None


def main():
  starts = dict([*routes(), *jobs(), *tasks()])
  if sys.argv[1:2] == ["--missing"]:
    plan, *coverage = [Path(name).read_text() for name in sys.argv[2:4]]
    missing = [start for start in starts if (named(start, plan) and not named(start, coverage[0]) if coverage else not named(start, plan))]
    print("\n".join(missing) or "Every start is accounted for.")
    sys.exit(bool(missing))
  print("\n".join(f"{start}  {detail}".rstrip() for start, detail in starts.items()))


main()
