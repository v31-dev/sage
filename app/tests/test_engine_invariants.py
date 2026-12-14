"""Structural invariants for Sage's operation engine, locks, facts, routes, and task catalog."""
import ast
import re
from collections import defaultdict
from functools import cache
from pathlib import Path

from services.containers.decisions import PRECEDENCE
from services.manager.queue import TASK_NAMES
from services.manager.settings import SETTING_SECTIONS

APP_DIR = Path(__file__).resolve().parents[1]
OPERATIONS_DOC = APP_DIR.parent / "docs" / "operations.md"

SKIP_PARTS = {"tests", ".venv", "__pycache__", "site-packages"}
CLIENT_LIBS = {"httpx", "requests", "boto3", "asyncssh", "acme", "dns", "socket", "subprocess"}
SUBPROCESS_CALLS = {"create_subprocess_exec", "create_subprocess_shell"}
LOCK_FORBIDDEN_CALLS = {"add_task", "add_tasks", "add_restore", "changed", "publish"}
ENQUEUE_CALLS = {"add_task", "add_tasks", "add_restore"}
QUEUE_READERS = {"task_snapshot", "has_task", "is_busy"}
SYNC_IO_ALLOWLIST = {
    # GET .../download intentionally checks archive existence and signs a presigned S3 URL inline.
    ("services/backups/download.py", "download_link"),
}


class _Module:
  def __init__(self, path: Path):
    self.path = path.relative_to(APP_DIR).as_posix()
    self.name = self.path[:-3]
    self.source = path.read_text()
    self.tree = ast.parse(self.source)
    self.manager = self.name.startswith("services/manager/")
    self.imports: dict[str, str] = {}
    package = self.name.rsplit("/", 1)[0].split("/") if "/" in self.name else []
    for node in ast.walk(self.tree):
      if isinstance(node, ast.Import):
        for alias in node.names:
          local = alias.asname or alias.name.split(".", 1)[0]
          target = alias.name if alias.asname else alias.name.split(".", 1)[0]
          self.imports[local] = target.replace(".", "/")
      elif isinstance(node, ast.ImportFrom):
        base = package[:len(package) - node.level + 1] if node.level else []
        if node.module:
          base = [*base, *node.module.split(".")]
        for alias in node.names:
          if alias.name != "*":
            self.imports[alias.asname or alias.name] = "/".join([*base, alias.name])


class _Function:
  def __init__(self, module: _Module, node: ast.FunctionDef | ast.AsyncFunctionDef, owner: str | None = None, parent: "_Function | None" = None):
    self.module, self.node, self.owner, self.parent = module, node, owner, parent
    self.name = f"{parent.name}.<{node.name}>" if parent else f"{owner}.{node.name}" if owner else node.name
    self.where = f"{module.path}:{node.lineno}"


def _own_nodes(node: ast.AST):
  nested = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
  stack = list(getattr(node, "body", ()))
  while stack:
    current = stack.pop()
    if isinstance(current, nested):
      continue
    yield current
    stack.extend(child for child in ast.iter_child_nodes(current) if not isinstance(child, nested))


def _root_name(expr: ast.AST) -> str | None:
  while isinstance(expr, (ast.Attribute, ast.Call, ast.Subscript)):
    expr = expr.func if isinstance(expr, ast.Call) else expr.value
  return expr.id if isinstance(expr, ast.Name) else None


def _dotted(expr: ast.AST) -> list[str]:
  parts = []
  while isinstance(expr, ast.Attribute):
    parts.append(expr.attr)
    expr = expr.value
  if isinstance(expr, ast.Name):
    parts.append(expr.id)
  return list(reversed(parts))


@cache
def _codebase():
  modules = [
      _Module(path) for path in sorted(APP_DIR.rglob("*.py"))
      if not any(part in SKIP_PARTS or part.startswith(".") for part in path.relative_to(APP_DIR).parts)
  ]
  functions: list[_Function] = []

  def visit(module, body, owner=None, parent=None):
    for node in body:
      if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        fn = _Function(module, node, owner, parent)
        functions.append(fn)
        visit(module, node.body, owner, fn)
      elif isinstance(node, ast.ClassDef) and parent is None:
        visit(module, node.body, node.name)

  for module in modules:
    visit(module, module.tree.body)

  classes = {node.name for m in modules for node in m.tree.body if isinstance(node, ast.ClassDef)}
  local_modules = {}
  for m in modules:
    local_modules[m.name] = m.name
    if m.name.endswith("/__init__"):
      local_modules[m.name[:-9]] = m.name

  # External client names imported or instantiated at module level or held on `self.<attr>`.
  client_names: dict[str, set[str]] = {}
  for m in modules:
    names = {
        (alias.asname or alias.name).split(".")[0]
        for node in ast.walk(m.tree) if isinstance(node, ast.Import)
        for alias in node.names if alias.name.split(".")[0] in CLIENT_LIBS
    }
    names |= {
        alias.asname or alias.name
        for node in ast.walk(m.tree) if isinstance(node, ast.ImportFrom)
        if node.module and node.module.split(".")[0] in CLIENT_LIBS
        for alias in node.names if alias.name != "*"
    }
    for node in m.tree.body:
      if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and _root_name(node.value) in names:
        names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
    client_names[m.path] = names

  held_clients: dict[tuple[str, str], set[str]] = defaultdict(set)
  for fn in functions:
    if not fn.owner:
      continue
    for node in _own_nodes(fn.node):
      if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and _root_name(node.value) in client_names[fn.module.path]:
        for target in node.targets:
          parts = _dotted(target)
          if len(parts) == 2 and parts[0] == "self":
            held_clients[(fn.module.path, fn.owner)].add(parts[1])

  by_method: dict[tuple[str, str], list[_Function]] = defaultdict(list)
  by_module_fn: dict[tuple[str, str], list[_Function]] = defaultdict(list)
  manager_methods: dict[str, list[_Function]] = defaultdict(list)
  nested: dict[tuple[_Function, str], _Function] = {}
  for fn in functions:
    if fn.parent is not None:
      nested[(fn.parent, fn.node.name)] = fn
    elif fn.owner:
      by_method[(fn.owner, fn.node.name)].append(fn)
      if fn.module.manager:
        manager_methods[fn.node.name].append(fn)
    else:
      by_module_fn[(fn.module.name, fn.node.name)].append(fn)

  def direct_io_calls(fn: _Function, nodes=None) -> list[str]:
    hits = []
    mod_clients = client_names[fn.module.path]
    cls_clients = held_clients[(fn.module.path, fn.owner)] if fn.owner else set()
    for node in (nodes if nodes is not None else _own_nodes(fn.node)):
      if not isinstance(node, ast.Call):
        continue
      parts = _dotted(node.func)
      root = _root_name(node.func)
      if root in mod_clients or (parts and parts[-1] in SUBPROCESS_CALLS):
        hits.append(ast.unparse(node.func))
      elif len(parts) >= 3 and parts[0] == "self" and parts[1] in cls_clients:
        hits.append(".".join(parts))
    return hits

  def infer_local_classes(fn: _Function) -> dict[str, set[str]]:
    inferred: dict[str, set[str]] = defaultdict(set)
    for node in _own_nodes(fn.node):
      if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
        val = node.value
        if isinstance(val, ast.Call):
          if isinstance(val.func, ast.Name) and val.func.id in classes:
            inferred[node.targets[0].id].add(val.func.id)
          elif isinstance(val.func, ast.Attribute) and val.func.attr == "session":
            inferred[node.targets[0].id].add("S3Session")
    return inferred

  def resolve_calls(fn: _Function, nodes=None) -> list[_Function]:
    inferred = infer_local_classes(fn)
    callees: list[_Function] = []
    for node in (_own_nodes(fn.node) if nodes is None else nodes):
      if not isinstance(node, ast.Call):
        continue
      func = node.func
      is_offload = (
          (isinstance(func, ast.Name) and func.id == "run_in_executor_with_context")
          or (isinstance(func, ast.Attribute) and func.attr == "run_in_executor_with_context")
      )
      if is_offload and node.args:
        func = node.args[0]
      if isinstance(func, ast.Name):
        if func.id in ENQUEUE_CALLS or func.id == "submit_with_context":
          continue
        scope = fn
        resolved = None
        while scope is not None:
          if (scope, func.id) in nested:
            resolved = [nested[(scope, func.id)]]
            break
          scope = scope.parent
        if resolved is None:
          if (fn.module.name, func.id) in by_module_fn:
            resolved = by_module_fn[(fn.module.name, func.id)]
          elif func.id in fn.module.imports:
            target = fn.module.imports[func.id]
            mod_name, _, sym = target.rpartition("/")
            resolved = by_module_fn.get((mod_name, sym), [])
        callees.extend(resolved or ())
      elif isinstance(func, ast.Attribute):
        if func.attr in ENQUEUE_CALLS:
          continue
        val = func.value
        if isinstance(val, ast.Name) and val.id == "self":
          callees.extend(manager_methods.get(func.attr, []) if fn.module.manager else by_method.get((fn.owner, func.attr), []))
        elif isinstance(val, ast.Call) and isinstance(val.func, ast.Name) and val.func.id in classes:
          owner = val.func.id
          callees.extend(manager_methods.get(func.attr, []) if owner == "Manager" else by_method.get((owner, func.attr), []))
        elif isinstance(val, ast.Name) and val.id in inferred:
          for owner in sorted(inferred[val.id]):
            callees.extend(by_method.get((owner, func.attr), []))
        elif isinstance(val, ast.Name) and fn.module.imports.get(val.id) in local_modules:
          callees.extend(by_module_fn.get((local_modules[fn.module.imports[val.id]], func.attr), []))
    return callees

  # Per-class methods that reach direct external I/O via `self.*`.
  io_methods: set[tuple[str, str, str]] = set()
  for fn in functions:
    if fn.owner and direct_io_calls(fn):
      top = fn
      while top.parent is not None:
        top = top.parent
      io_methods.add((top.module.path, top.owner, top.node.name))
  while True:
    more = set()
    for fn in functions:
      if not fn.owner:
        continue
      top = fn
      while top.parent is not None:
        top = top.parent
      key = (top.module.path, top.owner, top.node.name)
      if key in io_methods:
        continue
      for node in _own_nodes(fn.node):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
          if isinstance(node.func.value, ast.Name) and node.func.value.id == "self":
            if (fn.module.path, fn.owner, node.func.attr) in io_methods:
              more.add(key)
    if not more:
      break
    io_methods |= more

  return modules, functions, direct_io_calls, resolve_calls, io_methods, nested, by_method, by_module_fn


def test_no_asyncio_to_thread():
  modules, *_ = _codebase()
  violations = []
  for m in modules:
    for node in ast.walk(m.tree):
      if isinstance(node, ast.Call):
        parts = _dotted(node.func)
        if parts and parts[-1] == "to_thread":
          violations.append(f"{m.path}:{node.lineno}: {ast.unparse(node)}")
  assert not violations, "Use utils/executor.py helpers instead of asyncio.to_thread:\n" + "\n".join(violations)


def test_task_catalog_matches_task_names():
  ops = OPERATIONS_DOC.read_text()
  catalog = ops.split("## Task catalog", 1)[1].split("## Follow-up flows", 1)[0]
  documented = set()
  for line in catalog.splitlines():
    if not line.startswith("| `"):
      continue
    first_col = line.split("|")[1]
    head = re.split(r"\(|→|, as ", first_col)[0]
    for name in re.findall(r"`([a-z0-9_<>]+)`", head):
      if "<section>" in name:
        documented.update(name.replace("<section>", sec) for sec in SETTING_SECTIONS)
      else:
        documented.add(name)
  assert documented == set(TASK_NAMES), (
      f"docs/operations.md Task Catalog drifted from TASK_NAMES.\n"
      f"  Missing from catalog: {sorted(TASK_NAMES - documented)}\n"
      f"  Extra in catalog:     {sorted(documented - TASK_NAMES)}"
  )


def test_scoped_tasks_use_main_lane():
  _, functions, *_ = _codebase()
  violations = []
  for fn in functions:
    for node in _own_nodes(fn.node):
      if not isinstance(node, ast.Call):
        continue
      name = node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id if isinstance(node.func, ast.Name) else ""
      kw = {k.arg: k.value for k in node.keywords if k.arg is not None}
      is_enqueue = name in ENQUEUE_CALLS or (name == "dict" and {"task", "key"}.issubset(kw))
      if not is_enqueue:
        continue
      executor = kw.get("executor")
      if isinstance(executor, ast.Constant) and executor.value == "common":
        scopes = kw.get("scopes")
        empty = scopes is None or (isinstance(scopes, ast.Call) and isinstance(scopes.func, ast.Name)
                                   and scopes.func.id in ("set", "frozenset") and not scopes.args) or (
            isinstance(scopes, (ast.Set, ast.Tuple, ast.List)) and not scopes.elts)
        if not empty:
          violations.append(f"{fn.module.path}:{node.lineno} ({fn.name}): common lane with scopes={ast.unparse(scopes)}")
  assert not violations, "Scoped tasks must run on the 'main' lane, never 'common':\n" + "\n".join(violations)


def test_locks_and_transactions_stay_pure():
  _, functions, direct_io_calls, _, io_methods, *_ = _codebase()
  violations = []
  for fn in functions:
    if fn.module.path == "utils/queue.py" or (fn.module.path == "services/updates.py" and fn.name == "Fact.check"):
      continue
    for node in _own_nodes(fn.node):
      if not isinstance(node, ast.With):
        continue
      exprs = [ast.unparse(item.context_expr) for item in node.items]
      if not any("lock" in e.lower() or "atomic(" in e or e == "write()" for e in exprs):
        continue
      body_nodes = [child for stmt in node.body for child in ast.walk(stmt)]
      for hit in direct_io_calls(fn, body_nodes):
        violations.append(f"{fn.module.path}:{node.lineno} ({fn.name}): external I/O '{hit}' inside lock/tx")
      for call in body_nodes:
        if not isinstance(call, ast.Call):
          continue
        parts = _dotted(call.func)
        if not parts:
          continue
        last = parts[-1]
        if last in LOCK_FORBIDDEN_CALLS or last.startswith("request_"):
          violations.append(f"{fn.module.path}:{call.lineno} ({fn.name}): '{'.'.join(parts)}' inside lock/tx")
        elif last == "check" and isinstance(call.func, ast.Attribute) and not call.args and not call.keywords:
          violations.append(f"{fn.module.path}:{call.lineno} ({fn.name}): Fact '.check()' inside lock/tx")
        elif len(parts) == 2 and parts[0] == "self" and fn.owner and (fn.module.path, fn.owner, parts[1]) in io_methods:
          violations.append(f"{fn.module.path}:{call.lineno} ({fn.name}): I/O helper 'self.{parts[1]}' inside lock/tx")
  assert not violations, "Locks and DB transactions must not hold across I/O, enqueues, Fact checks, or publishes:\n" + "\n".join(violations)


def test_fact_callbacks_respect_lock_order_and_queue_facts_publish_only():
  _, functions, _, resolve_calls, _, nested, by_method, by_module_fn = _codebase()
  violations = []
  for fn in functions:
    top = fn
    while top.parent is not None:
      top = top.parent
    is_queue_fact = top.node.name.endswith("_queue_facts")
    for node in _own_nodes(fn.node):
      if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Fact"):
        continue
      cb_node = next((k.value for k in node.keywords if k.arg == "on_change"), None)
      if cb_node is None:
        continue
      targets: list[_Function] = []
      if isinstance(cb_node, ast.Name):
        scope = fn
        while scope is not None:
          if (scope, cb_node.id) in nested:
            targets.append(nested[(scope, cb_node.id)])
            break
          scope = scope.parent
        if not targets:
          targets.extend(by_module_fn.get((fn.module.name, cb_node.id), ()))
      elif isinstance(cb_node, ast.Attribute) and isinstance(cb_node.value, ast.Name) and cb_node.value.id == "self" and fn.owner:
        targets.extend(by_method.get((fn.owner, cb_node.attr), ()))
      elif isinstance(cb_node, ast.Lambda):
        for child in ast.walk(cb_node.body):
          if not isinstance(child, ast.Call):
            continue
          parts = _dotted(child.func)
          last = parts[-1] if parts else ""
          if last == "check" and isinstance(child.func, ast.Attribute) and not child.args and not child.keywords:
            violations.append(f"{fn.module.path}:{child.lineno} ({fn.name}): Fact lambda calls '.check()'")
          if is_queue_fact and (last in ENQUEUE_CALLS or last.startswith("request_")):
            violations.append(f"{fn.module.path}:{child.lineno} ({fn.name}): queue fact lambda enqueues '{'.'.join(parts)}'")

      seen, stack = set(targets), list(targets)
      while stack:
        cur = stack.pop()
        for child in _own_nodes(cur.node):
          if not isinstance(child, ast.Call):
            continue
          parts = _dotted(child.func)
          last = parts[-1] if parts else ""
          if last == "check" and isinstance(child.func, ast.Attribute) and not child.args and not child.keywords:
            violations.append(f"{cur.module.path}:{child.lineno} ({cur.name}): Fact callback calls '.check()'")
          if is_queue_fact and (last in ENQUEUE_CALLS or last.startswith("request_")):
            violations.append(f"{cur.module.path}:{child.lineno} ({cur.name}): queue fact enqueues '{'.'.join(parts)}'")
        for callee in resolve_calls(cur):
          if callee not in seen and callee.module.path == cur.module.path:
            seen.add(callee)
            stack.append(callee)
  assert not violations, "Fact callback invariant violation:\n" + "\n".join(violations)


def test_fact_computations_and_callbacks_reach_no_external_io():
  _, functions, direct_io_calls, resolve_calls, *_ = _codebase()
  io_by_fn = {fn: hits for fn in functions if (hits := direct_io_calls(fn))}
  violations = []
  for fn in functions:
    for node in _own_nodes(fn.node):
      if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Fact"):
        continue
      # `Fact(compute, source=None, on_change=None)`: the source is a name, not code.
      entries = [*node.args[:1], *node.args[2:3], *(k.value for k in node.keywords if k.arg in ("compute", "on_change"))]
      for entry in entries:
        # A reference is resolved as if it were called; a lambda's body is walked in place.
        nodes = list(ast.walk(entry.body)) if isinstance(entry, ast.Lambda) else [ast.Call(func=entry, args=[], keywords=[])]
        label = f"{fn.where} ({fn.name}: Fact {ast.unparse(entry)})"
        if hits := direct_io_calls(fn, nodes):
          violations.append(f"{label}: {', '.join(sorted(set(hits)))}")
        stack = [(callee, [callee.name]) for callee in resolve_calls(fn, nodes)]
        seen = {callee for callee, _ in stack}
        while stack:
          cur, path = stack.pop()
          if cur in io_by_fn:
            violations.append(f"{label} -> {' -> '.join(path)}: {', '.join(sorted(set(io_by_fn[cur])))}")
            continue
          for callee in resolve_calls(cur):
            if callee not in seen:
              seen.add(callee)
              stack.append((callee, [*path, callee.name]))
  assert not violations, "Fact computations and callbacks run under the Fact's lock, mostly on the event loop, and " \
      "must not reach external I/O:\n" + "\n".join(violations)


def _constant_names(expr: ast.AST | None) -> set[str]:
  """The task names an expression can take: a string, or either branch of a conditional."""
  if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
    return {expr.value}
  if isinstance(expr, ast.IfExp):
    return _constant_names(expr.body) | _constant_names(expr.orelse)
  return set()


def _task_name(keywords: dict[str, ast.AST]) -> set[str]:
  """A request's task names: its `name`, else the first part of its `key`."""
  if "name" in keywords:
    return _constant_names(keywords["name"])
  key = keywords.get("key")
  return _constant_names(key.elts[0]) if isinstance(key, ast.Tuple) and key.elts else set()


# The builders of the worker's scopes a task can hold, and the scope that owns each prefix of the units a task stops: a
# unit of a placement its placement, all of them the whole worker, the builds' the build lock, the stack's the stack.
SCOPE_BUILDERS = ("placement_scope", "worker_scope", "stack_scope", "build_scope")
UNIT_OWNERS = {"placement": "placement_scope", "UNIT_PREFIX": "worker_scope", "BUILD_UNIT": "build_scope",
               "WORKER_UNIT": "stack_scope"}


def _scope_builders(expr: ast.AST | None) -> frozenset[str]:
  if expr is None:
    return frozenset()
  return frozenset(name for node in ast.walk(expr) if isinstance(node, ast.Call)
                   and (name := (_dotted(node.func) or [""])[-1]) in SCOPE_BUILDERS)


@cache
def _task_sites() -> list[tuple[str, frozenset[str], ast.AST | None, frozenset[str]]]:
  """Each enqueue site in the manager: where it is, the task names it can queue, its task expression and which of
  `SCOPE_BUILDERS` its scopes hold. A request builder (a manager method returning `dict(task=<param>, key=...,
  name=<param>)`) is read at its callers, bound to its parameters, and holds the scopes its own body builds; a request
  made as `dict(task=self.<method>, key=...)` elsewhere, for `add_tasks`, is a site of its own."""
  _, functions, *_ = _codebase()
  builders = {}
  for fn in functions:
    if not fn.module.manager:
      continue
    parameters = [arg.arg for arg in fn.node.args.args][1 if fn.owner else 0:]
    for node in _own_nodes(fn.node):
      if (isinstance(node, ast.Return) and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name)
              and node.value.func.id == "dict"):
        keywords = {k.arg: k.value for k in node.value.keywords if k.arg}
        task, name = keywords.get("task"), keywords.get("name")
        if (isinstance(task, ast.Name) and task.id in parameters and isinstance(name, ast.Name)
                and name.id in parameters and "key" in keywords):
          builders[fn.node.name] = (parameters, task.id, name.id, _scope_builders(fn.node))

  sites = []
  for fn in functions:
    if not fn.module.manager:
      continue
    for node in _own_nodes(fn.node):
      if not isinstance(node, ast.Call):
        continue
      called = node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id if isinstance(node.func, ast.Name) else ""
      keywords = {k.arg: k.value for k in node.keywords if k.arg}
      if (called in ENQUEUE_CALLS or (called == "dict" and fn.node.name not in builders and "key" in keywords)) and "task" in keywords:
        sites.append((f"{fn.module.path}:{node.lineno}", frozenset(_task_name(keywords)), keywords["task"],
                      _scope_builders(keywords.get("scopes"))))
      elif called in builders:
        parameters, task_parameter, name_parameter, scopes = builders[called]
        bound = {**dict(zip(parameters, node.args)), **keywords}
        sites.append((f"{fn.module.path}:{node.lineno}", frozenset(_constant_names(bound.get(name_parameter))),
                      bound.get(task_parameter), scopes))
  return sites


def _task_bodies(task: ast.AST | None) -> list[_Function]:
  """The manager methods a site's task expression (`self.<method>`) names."""
  if not (isinstance(task, ast.Attribute) and isinstance(task.value, ast.Name) and task.value.id == "self"):
    return []
  _, functions, *_ = _codebase()
  return [fn for fn in functions if fn.module.manager and fn.owner and fn.parent is None and fn.node.name == task.attr]


def test_tasks_a_request_cancels_are_coroutines():
  """The queue cancels only running coroutine tasks (`admit`), so a sync body named in a `cancels` of `PRECEDENCE`
  would be left running and its Stop or Delete would wait behind it instead of taking it over."""
  cancellable = {name for rule in PRECEDENCE.values() for name in rule.cancels}
  found, violations = set(), []
  for where, names, task, _ in _task_sites():
    names &= cancellable
    if not names:
      continue
    found |= names
    bodies = _task_bodies(task)
    if not bodies:
      violations.append(f"{where}: task of {sorted(names)} not resolved: {ast.unparse(task) if task else None}")
    for body in bodies:
      if not isinstance(body.node, ast.AsyncFunctionDef):
        violations.append(f"{where}: {sorted(names)} runs sync {body.name} ({body.where})")
  missing = cancellable - found
  assert not missing, f"No enqueue site found for tasks PRECEDENCE cancels: {sorted(missing)}"
  assert not violations, "Tasks a Stop or Delete cancels must be coroutines:\n" + "\n".join(violations)


def _unit_stops(body: _Function) -> tuple[list[str], set[str], bool]:
  """What a task body reaches, through the manager's calls and `begin_lifecycle`'s `prepare`: its commands on a worker
  that are not listings, the prefixes of the units it stops (`UNIT_OWNERS`' keys: `stop_leftovers` with a container
  stops its placement's, without one the stack's) and whether it reaches `_attach_traefik`."""
  _, _, _, resolve_calls, _, nested, *_ = _codebase()
  commands, stopped, attaches, seen, stack = [], set(), False, set(), [body]
  while stack:
    fn = stack.pop()
    if fn in seen or fn.module.path == "services/tailscale.py" or fn.node.name == "stop_leftovers":
      continue
    seen.add(fn)
    for node in _own_nodes(fn.node):
      if not isinstance(node, ast.Call):
        continue
      called = (_dotted(node.func) or [""])[-1]
      for keyword in node.keywords:
        scope = fn
        while keyword.arg == "prepare" and isinstance(keyword.value, ast.Name) and scope is not None:
          if (scope, keyword.value.id) in nested:
            stack.append(nested[(scope, keyword.value.id)])
            break
          scope = scope.parent
      if called == "stop_leftovers":
        stopped.add("placement" if len(node.args) >= 2 or any(k.arg == "container_id" for k in node.keywords) else "WORKER_UNIT")
      elif called == "_attach_traefik":
        attaches = True
      elif called == "stop_units_command":
        prefix = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "prefix"), None)
        if isinstance(prefix, ast.Name) and prefix.id in UNIT_OWNERS:
          stopped.add(prefix.id)
      elif called == "exec_command" and not (
              any(k.arg == "listing" and isinstance(k.value, ast.Constant) and k.value.value is True for k in node.keywords)
              and not any(k.arg == "unit" and not (isinstance(k.value, ast.Constant) and k.value.value is None)
                          for k in node.keywords)):
        commands.append(f"{fn.module.path}:{node.lineno}")
    stack.extend(resolve_calls(fn))
  return commands, stopped, attaches


def test_tasks_stop_only_the_units_their_scopes_own():
  """Stopping a unit stops the work in it, so a task stops only the units of a prefix whose owning scope it holds, or
  an ancestor of it (`worker_scope`): a placement's its placement, every placement's the whole worker, the builds' the
  worker's build lock, the stack's the stack. Otherwise it could stop the work of a task running beside it."""
  checked, violations = set(), []
  for where, names, task, scopes in _task_sites():
    for body in _task_bodies(task):
      _, stopped, _ = _unit_stops(body)
      for prefix in stopped:
        checked.add(prefix)
        if not {UNIT_OWNERS[prefix], "worker_scope"} & scopes:
          violations.append(f"{where}: {body.name} ({body.where}) stops {prefix} units holding {sorted(scopes) or 'no scope'}")
  assert checked == set(UNIT_OWNERS), f"No task found stopping {sorted(set(UNIT_OWNERS) - checked)} units."
  assert not violations, "Tasks must hold the scope that owns the units they stop:\n" + "\n".join(violations)


def test_placement_writers_stop_their_leftovers():
  """A unit a cancel couldn't stop is contained only by the next writer of its placement stopping what earlier work
  there left running (`stop_leftovers` with the container) before its runtime, volume or network steps, by a
  `worker_scope` task reaching `_attach_traefik` stopping all leftover placement units (`stop_units_command(UNIT_PREFIX)`),
  and by every writer holding a worker's build lock stopping its leftover build units (`stop_units_command(BUILD_UNIT)`).
  Reached, not ordered: where the stop comes in the body is the body's, `begin_lifecycle`'s `prepare` included."""
  checked, checked_worker, checked_build, violations = set(), set(), set(), []
  for where, names, task, scopes in _task_sites():
    if not scopes:
      continue
    bodies = _task_bodies(task)
    if not bodies:
      violations.append(f"{where}: task of {sorted(names)} not resolved: {ast.unparse(task) if task else None}")
    for body in bodies:
      commands, stopped, attaches = _unit_stops(body)
      stops, stops_all_units = "placement" in stopped, "UNIT_PREFIX" in stopped
      if "build_scope" in scopes:
        checked_build.add(body.name)
        if commands and "BUILD_UNIT" not in stopped:
          violations.append(f"{where}: {body.name} ({body.where}) runs {', '.join(sorted(set(commands)))} without stopping "
                            "the worker's leftover build units")
      if "placement_scope" in scopes:
        checked.add(body.name)
        if commands and not stops:
          violations.append(f"{where}: {body.name} ({body.where}) runs {', '.join(sorted(set(commands)))} without stopping "
                            "its containers' leftovers")
      if "worker_scope" in scopes and attaches:
        checked_worker.add(body.name)
        if not stops_all_units:
          violations.append(f"{where}: {body.name} ({body.where}) reaches _attach_traefik without stopping placement "
                            "leftovers (`stop_units_command(UNIT_PREFIX)`)")
  assert checked, "No task holding a placement_scope was found."
  assert checked_worker, "No task holding a worker_scope reaching _attach_traefik was found."
  assert checked_build, "No task holding a build_scope was found."
  assert not violations, "Placement writers must stop their leftovers:\n" + "\n".join(violations)


def test_no_queue_readers_read_identity_from_params():
  _, functions, *_ = _codebase()
  violations = []
  for fn in functions:
    if fn.module.path == "utils/queue.py":
      continue
    reads_queue = any(
        isinstance(n, ast.Call) and ((isinstance(n.func, ast.Attribute) and n.func.attr in QUEUE_READERS)
                                     or (isinstance(n.func, ast.Name) and n.func.id in QUEUE_READERS))
        for n in _own_nodes(fn.node)
    )
    if not reads_queue:
      continue
    for node in _own_nodes(fn.node):
      if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and node.slice.value == "params":
        violations.append(f"{fn.module.path}:{node.lineno} ({fn.name}): reads ['params']")
      elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get"
            and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "params"):
        violations.append(f"{fn.module.path}:{node.lineno} ({fn.name}): reads .get('params')")
  assert not violations, "Queue readers must read identity from key/scope/name, never params:\n" + "\n".join(violations)


def test_no_sync_external_io_in_routes_middleware_or_info():
  _, functions, direct_io_calls, resolve_calls, *_ = _codebase()
  io_by_fn = {fn: hits for fn in functions if (hits := direct_io_calls(fn))}
  entries = [
      fn for fn in functions
      if fn.module.name.startswith("routes/")
      or fn.module.name in ("api", "api_ingest", "api_health")
      or (fn.module.name == "services/manager/platform" and fn.node.name == "info")
  ]
  violations = []
  for entry in entries:
    seen = {entry}
    stack = [(entry, [entry.name])]
    while stack:
      cur, path = stack.pop()
      if (cur.module.path, cur.name) in SYNC_IO_ALLOWLIST:
        continue
      if cur in io_by_fn:
        violations.append(f"{entry.where} ({' -> '.join(path)}): {', '.join(sorted(set(io_by_fn[cur])))}")
        continue
      for callee in resolve_calls(cur):
        if callee not in seen:
          seen.add(callee)
          stack.append((callee, [*path, callee.name]))
  assert not violations, "Sync external I/O reachable from routes, middleware, or GET /api:\n" + "\n".join(violations)


def _raises_running(nodes) -> bool:
  for node in nodes:
    if not isinstance(node, ast.Call):
      continue
    called = (_dotted(node.func) or [""])[-1]
    if called == "exec_command" and any(
            k.arg == "unit" and not (isinstance(k.value, ast.Constant) and k.value.value is None)
            for k in node.keywords):
      return True
    if called == "CommandError" and any(
            k.arg == "running" and not (isinstance(k.value, ast.Constant) and k.value.value is False)
            for k in node.keywords):
      return True
  return False


def test_still_running_guards_cover_a_unit_command():
  """`still_running(error)` is only True for a `CommandError(..., running=True)` (raised by `exec_command` with
  `unit=` or by a helper that marks `running=True`). An `except` block checking `still_running(...)` whose `try` body
  reaches none is dead code and silently swallows failures of uncontained commands."""
  _, functions, _, resolve_calls, *_ = _codebase()
  checked, violations = 0, []
  for fn in functions:
    for node in _own_nodes(fn.node):
      if not isinstance(node, ast.Try):
        continue
      checks_running = any(
          isinstance(n, ast.Call) and ((_dotted(n.func) or [""])[-1] == "still_running")
          for handler in node.handlers for n in ast.walk(handler))
      if not checks_running:
        continue
      checked += 1
      try_nodes = [n for stmt in node.body for n in ast.walk(stmt)]
      if _raises_running(try_nodes):
        continue
      seen, stack, found = set(), resolve_calls(fn, try_nodes), False
      while stack:
        callee = stack.pop()
        if callee in seen:
          continue
        seen.add(callee)
        if _raises_running(_own_nodes(callee.node)):
          found = True
          break
        stack.extend(resolve_calls(callee))
      if not found:
        violations.append(f"{fn.module.path}:{node.lineno} ({fn.name}): except checks still_running() but try reaches no unit command")
  assert checked > 0, "No try/except blocks checking still_running() were found."
  assert not violations, "Dead still_running() guards (try block reaches no unit-bearing exec_command):\n" + "\n".join(violations)
