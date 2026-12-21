"""Structural invariants for Sage's operation engine, locks, facts, routes, and task catalog."""
import ast
import importlib
import logging
import re
from collections import defaultdict
from functools import cache
from pathlib import Path

from services.containers.decisions import PRECEDENCE
from services.manager.queue import TASK_NAMES
from services.manager.settings import SETTING_SECTIONS
from services.settings import SETTING_DEFINITIONS
from services.updates import UpdateFeed, UpdateTopic

APP_DIR = Path(__file__).resolve().parents[1]
OPERATIONS_DOC = APP_DIR.parent / "docs" / "operations.md"
BACKEND_DOC = APP_DIR.parent / "docs" / "backend.md"

SKIP_PARTS = {"tests", ".venv", "__pycache__", "site-packages"}
CLIENT_LIBS = {"httpx", "requests", "boto3", "asyncssh", "acme", "dns", "socket", "subprocess"}
CLIENT_FACTORIES = {
    "httpx": {"Client", "AsyncClient"}, "requests": {"Session", "session"}, "boto3": {"Session", "client"},
    "acme": {"ClientV2", "ClientNetwork"}, "dns": {"Resolver"},
}
SUBPROCESS_CALLS = {"create_subprocess_exec", "create_subprocess_shell"}
ENQUEUE_CALLS = {"add_task", "add_tasks", "add_restore"}
QUEUE_MUTATIONS = ENQUEUE_CALLS | {
    "cancel_tasks", "cancel_task", "pause_tasks", "resume_tasks",
    "end_restore", "stop_tasks", "dispatch_tick",
}
LOCK_FORBIDDEN_CALLS = QUEUE_MUTATIONS | {"changed", "publish"}
QUEUE_READERS = {"task_snapshot", "has_task", "is_busy"}
# The helpers that call what they are handed in their caller's place: its retries, a partial, and a function run on a
# pool and awaited. (A task queued, a Fact's computation and callback and `submit_with_context` run it later or apart.)
CALLING_HELPERS = {"retry", "retry_async", "partial", "run_in_executor_with_context"}
# Locks held across I/O on purpose: a per-host single-flight of the SSH connect, which only that host's commands wait on.
LOCK_IO_ALLOWLIST = {("services/tailscale.py", "Tailscale._get_conn")}
SYNC_IO_ALLOWLIST = {
    # GET .../download intentionally checks archive existence and signs a presigned S3 URL inline.
    ("services/backups/download.py", "download_link"),
}
# Operational keys allowed in recorded task `params` (IDs, flags, timing, causes). Editable user content, secrets, and
# frozen snapshots belong in `inputs` so they are never recorded in task history or pushed in queue snapshots.
TASK_PARAM_KEYS = {
    "application_id", "backup_id", "build", "cause", "container_id", "container_ids", "domain_id", "force",
    "hostname", "incident", "key", "requested_at", "s3_path", "section", "slot", "storage_id", "volume_id",
    "volume_ids", "worker", "workers",
}
# Dynamic `params` spreads that intentionally record non-secret operational summaries of what was tested.
DYNAMIC_PARAM_SPREAD_ALLOWLIST = {("services/manager/settings.py", "TESTED")}
# Settings read at import because what they build is built there: the Socket.IO server's pings, whether the UI is
# served, and the digests and path of templates shipped with the code.
IMPORT_CONFIG_ALLOWLIST = {
    ("routes/updates.py", "UPDATES_PING_INTERVAL_SECONDS"), ("routes/updates.py", "UPDATES_PING_TIMEOUT_SECONDS"),
    ("api.py", "STATIC_DIR"), ("services/certs.py", "TEMPLATES_DIR"), ("services/containers/rendering.py", "TEMPLATES_DIR"),
    ("services/domains/config.py", "TEMPLATES_DIR"), ("services/domains/discovery.py", "TEMPLATES_DIR"),
}


class _Module:
  def __init__(self, path: str, source: str):
    self.path = path
    self.name = self.path[:-3]
    self.source = source
    self.tree = ast.parse(self.source)
    self.manager = self.name.startswith("services/manager/")
    self.imports: dict[str, str] = {}
    self.wildcards: list[str] = []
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
          if alias.name == "*":
            self.wildcards.append("/".join(base))
          else:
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


def _passed_calls(nodes) -> list[ast.AST]:
  """`nodes` with what the calls among them hand a helper in `CALLING_HELPERS` to run: a function or method, as a call
  of it, and the nodes of a lambda."""
  nodes, expanded = list(nodes), []
  while nodes:
    node = nodes.pop()
    expanded.append(node)
    if not isinstance(node, ast.Call) or (_dotted(node.func) or [""])[-1] not in CALLING_HELPERS:
      continue
    for arg in (*node.args, *(keyword.value for keyword in node.keywords)):
      if isinstance(arg, ast.Starred):
        arg = arg.value
      if isinstance(arg, ast.Lambda):
        nodes.extend(ast.walk(arg.body))
      elif isinstance(arg, (ast.Name, ast.Attribute)):
        expanded.append(ast.Call(func=arg, args=[], keywords=[], lineno=node.lineno))
  return expanded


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
  return _analyze([
      _Module(path.relative_to(APP_DIR).as_posix(), path.read_text()) for path in sorted(APP_DIR.rglob("*.py"))
      if not any(part in SKIP_PARTS or part.startswith(".") for part in path.relative_to(APP_DIR).parts)
  ])


def _analyze(modules: list[_Module]):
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
        if not node.level and node.module and node.module.split(".")[0] in CLIENT_LIBS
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
  nested: dict[tuple[_Function, str], _Function] = {}
  for fn in functions:
    if fn.parent is not None:
      nested[(fn.parent, fn.node.name)] = fn
    elif fn.owner:
      by_method[(fn.owner, fn.node.name)].append(fn)
    else:
      by_module_fn[(fn.module.name, fn.node.name)].append(fn)

  bases = {node.name: [base.id for base in node.bases if isinstance(base, ast.Name) and base.id in classes]
           for m in modules for node in m.tree.body if isinstance(node, ast.ClassDef)}

  def ancestors(cls: str) -> set[str]:
    found, stack = set(), [cls]
    while stack:
      if (current := stack.pop()) not in found:
        found.add(current)
        stack.extend(bases.get(current, ()))
    return found

  # A mixin's `self` is any class composed from it, so its methods resolve across all of their ancestors.
  family = {cls: set().union(*(ancestors(sub) for sub in bases if cls in ancestors(sub))) for cls in bases}

  def methods(owners: set[str], name: str) -> list[_Function]:
    return [method for owner in sorted(owners) for method in by_method.get((owner, name), [])]

  def direct_io_calls(fn: _Function, nodes=None) -> list[str]:
    hits = []
    _, clients = infer_locals(fn)
    cls_clients = held_clients[(fn.module.path, fn.owner)] if fn.owner else set()
    for node in _passed_calls(nodes if nodes is not None else _own_nodes(fn.node)):
      if not isinstance(node, ast.Call):
        continue
      parts = _dotted(node.func)
      root = _root_name(node.func)
      if root in clients or (parts and parts[-1] in SUBPROCESS_CALLS):
        hits.append(ast.unparse(node.func))
      elif len(parts) >= 3 and parts[0] == "self" and parts[1] in cls_clients:
        hits.append(".".join(parts))
    return hits

  def annotated_classes(annotation: ast.AST | None) -> set[str]:
    """The classes of the codebase an annotation names: `S3Session`, `S3Session | None`, `"S3Session"`."""
    if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
      return annotated_classes(ast.parse(annotation.value, mode="eval").body)
    if isinstance(annotation, ast.BinOp) and isinstance(annotation.op, ast.BitOr):
      return annotated_classes(annotation.left) | annotated_classes(annotation.right)
    if isinstance(annotation, ast.Subscript) and _dotted(annotation.value)[-1:] == ["Optional"]:
      return annotated_classes(annotation.slice)
    return {annotation.id} if isinstance(annotation, ast.Name) and annotation.id in classes else set()

  def resolve(fn: _Function, func: ast.AST, inferred: dict[str, set[str]]) -> list[_Function]:
    if isinstance(func, ast.Name):
      if func.id in ENQUEUE_CALLS or func.id == "submit_with_context":
        return []
      scope = fn
      while scope is not None:
        if (scope, func.id) in nested:
          return [nested[(scope, func.id)]]
        scope = scope.parent
      if (fn.module.name, func.id) in by_module_fn:
        return by_module_fn[(fn.module.name, func.id)]
      mod_name, _, sym = fn.module.imports.get(func.id, "").rpartition("/")
      return by_module_fn.get((mod_name, sym), [])
    if isinstance(func, ast.Attribute) and func.attr not in ENQUEUE_CALLS:
      val = func.value
      if isinstance(val, ast.Call) and isinstance(val.func, ast.Name) and val.func.id in classes:
        return methods(ancestors(val.func.id), func.attr)
      if isinstance(val, ast.Name):
        if val.id == "self":
          return methods(family.get(fn.owner, set()), func.attr)
        if val.id in inferred:
          return methods(set().union(*(ancestors(owner) for owner in inferred[val.id])), func.attr)
        module = local_modules.get(fn.module.imports.get(val.id))
        if module:
          return by_module_fn.get((module, func.attr), [])
    return []

  @cache
  def infer_locals(fn: _Function) -> tuple[dict[str, set[str]], set[str]]:
    """Local receivers of method calls, including clients created outside a lock and captured by a helper."""
    inferred: dict[str, set[str]] = defaultdict(set)
    if fn.parent is None:
      clients = client_names[fn.module.path].copy()
    else:
      outer, outer_clients = infer_locals(fn.parent)
      free = _free_names(fn.node)
      clients = outer_clients & free
      for name in outer.keys() & free:
        inferred[name] |= outer[name]
    arguments = fn.node.args
    for arg in (*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs):
      inferred[arg.arg] = annotated_classes(arg.annotation)
      clients.discard(arg.arg)

    def bind(target: ast.AST, value: ast.AST | None):
      if isinstance(target, ast.Tuple) and isinstance(value, ast.Tuple):
        for item, expr in zip(target.elts, value.elts):
          bind(item, expr)
      elif isinstance(value, ast.IfExp):
        bind(target, value.body)
        bind(target, value.orelse)
      elif isinstance(target, ast.Name) and isinstance(value, ast.Name):
        if value.id in clients:
          clients.add(target.id)
        if value.id in inferred:
          inferred[target.id] |= inferred[value.id]
      elif isinstance(target, ast.Name) and isinstance(value, ast.Call):
        func = value.func
        if isinstance(func, ast.Name) and func.id in classes:
          inferred[target.id].add(func.id)
        else:
          for factory in resolve(fn, func, inferred):
            inferred[target.id] |= annotated_classes(factory.node.returns)
        imported = fn.module.imports.get(_root_name(func), "")
        factory_name = func.attr if isinstance(func, ast.Attribute) else imported.rsplit("/", 1)[-1]
        if factory_name in CLIENT_FACTORIES.get(imported.split("/", 1)[0], ()):
          clients.add(target.id)

    assignments = [node for node in _own_nodes(fn.node) if isinstance(node, (ast.Assign, ast.AnnAssign))]
    for node in reversed(assignments):
      for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
        bind(target, node.value)
    return inferred, clients

  def resolve_calls(fn: _Function, nodes=None) -> list[_Function]:
    inferred, _ = infer_locals(fn)
    calls = _passed_calls(_own_nodes(fn.node) if nodes is None else nodes)
    return [callee for node in calls if isinstance(node, ast.Call) for callee in resolve(fn, node.func, inferred)]

  return modules, functions, direct_io_calls, resolve_calls, nested


def test_no_asyncio_to_thread_or_raw_run_in_executor():
  """Blocking work goes to a pool through `utils/executor.py`, which carries the context (`task_id`) across: never
  `asyncio.to_thread`, and `loop.run_in_executor` and a pool of its own only there. A function of a module that reads
  the `task_id` context never takes a parameter of that name, which would hide it (the queue's own API names the tasks
  it holds so)."""
  modules, functions, *_ = _codebase()
  violations = []
  for m in modules:
    for node in ast.walk(m.tree):
      if isinstance(node, ast.Call):
        parts = _dotted(node.func)
        if parts and (parts[-1] == "to_thread" or (parts[-1] in ("run_in_executor", "ThreadPoolExecutor", "ProcessPoolExecutor")
                                                   and m.path != "utils/executor.py")):
          violations.append(f"{m.path}:{node.lineno}: {ast.unparse(node)}")
  for fn in functions:
    arguments = fn.node.args
    if (fn.module.path != "utils/queue.py" and fn.module.imports.get("task_id") == "utils/logging/task_id"
            and "task_id" in [arg.arg for arg in (*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs)]):
      violations.append(f"{fn.where} ({fn.name}): a task_id parameter hides the task_id context")
  assert not violations, "Use utils/executor.py helpers and the task_id context:\n" + "\n".join(violations)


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
        # Every section is checked; only those saved in the UI (`SETTING_DEFINITIONS`) are tested there.
        sections = SETTING_DEFINITIONS if name.startswith("test_") else SETTING_SECTIONS
        documented.update(name.replace("<section>", sec) for sec in sections)
      else:
        documented.add(name)
  assert documented == set(TASK_NAMES), (
      f"docs/operations.md Task Catalog drifted from TASK_NAMES.\n"
      f"  Missing from catalog: {sorted(TASK_NAMES - documented)}\n"
      f"  Extra in catalog:     {sorted(documented - TASK_NAMES)}"
  )


def test_pushed_updates_doc_names_every_topic_and_feed():
  """Every topic and feed is listed under Pushed Updates' Topics in docs/backend.md, by the name a page follows (a
  source's name after `→` doesn't count)."""
  section = BACKEND_DOC.read_text().split("## Pushed Updates", 1)[1]
  listing = section.split("- **Topics**", 1)[1].split("- **Sources**", 1)[0]
  documented = {name for line in listing.splitlines()
                for name in re.findall(r"`([a-z][a-z-]*)(?::<[^`]+)?`", line.split("→", 1)[0])}
  names = {str(name) for name in (*UpdateTopic, *UpdateFeed)}
  assert names <= documented, f"docs/backend.md Pushed Updates misses: {sorted(names - documented)}"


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


def _forbidden_under_lock(nodes) -> list[str]:
  """What among `nodes` a lock or transaction may not be held across: an enqueue, a request, a publish, a Fact check."""
  hits = []
  for call in nodes:
    if not isinstance(call, ast.Call) or not (parts := _dotted(call.func)):
      continue
    last = parts[-1]
    if last in LOCK_FORBIDDEN_CALLS or last.startswith("request_"):
      hits.append(".".join(parts))
    elif last == "check" and isinstance(call.func, ast.Attribute) and not call.args and not call.keywords:
      hits.append(f"Fact '{'.'.join(parts)}()'")
  return hits


def _lock_violations(codebase) -> list[str]:
  _, functions, direct_io_calls, resolve_calls, *_ = codebase
  io_by_fn = {fn: hits for fn in functions if (hits := direct_io_calls(fn))}
  violations = []
  for fn in functions:
    if (fn.module.path == "utils/queue.py" or (fn.module.path == "services/updates.py" and fn.name == "Fact.check")
            or (fn.module.path, fn.name) in LOCK_IO_ALLOWLIST):
      continue
    for node in _own_nodes(fn.node):
      if not isinstance(node, (ast.With, ast.AsyncWith)):
        continue
      exprs = [ast.unparse(item.context_expr) for item in node.items]
      if not any("lock" in e.lower() or "atomic(" in e or e == "write()" for e in exprs):
        continue
      body_nodes = [child for stmt in node.body for child in ast.walk(stmt)]
      label = f"{fn.module.path}:{node.lineno} ({fn.name})"
      for hit in direct_io_calls(fn, body_nodes):
        violations.append(f"{label}: external I/O '{hit}' inside lock/tx")
      for hit in _forbidden_under_lock(body_nodes):
        violations.append(f"{label}: '{hit}' inside lock/tx")
      stack = [(callee, [callee.name]) for callee in resolve_calls(fn, body_nodes)]
      seen = {callee for callee, _ in stack}
      while stack:
        cur, path = stack.pop()
        reached = [*(f"external I/O '{hit}'" for hit in io_by_fn.get(cur, ())),
                   *(f"'{hit}'" for hit in _forbidden_under_lock(_own_nodes(cur.node)))]
        if reached:
          violations.append(f"{label} -> {' -> '.join(path)}: {', '.join(sorted(set(reached)))} inside lock/tx")
          continue
        for callee in resolve_calls(cur):
          if callee not in seen:
            seen.add(callee)
            stack.append((callee, [*path, callee.name]))
  return violations


def test_locks_and_transactions_stay_pure():
  """A lock or DB transaction (`with` or `async with`) is never held across external I/O, an enqueue, a request, a
  publish or a Fact check: neither in its body nor in what its body calls, through the codebase."""
  violations = _lock_violations(_codebase())
  assert not violations, "Locks and DB transactions must not hold across I/O, enqueues, Fact checks, or publishes:\n" + "\n".join(violations)


def test_lock_check_follows_annotated_factories():
  store = _Module("store.py", """
import requests

class Session:
  def read(self):
    return requests.get(url)

  def identity(self):
    return self.name

class Store:
  def session(self) -> "Session":
    return Session()

def configured() -> Session | None:
  return Store().session()
""")
  caller = _Module("caller.py", """
from store import Store, configured as current

def lookup(lock):
  session, now = current(), clock()
  with lock:
    if session is not None:
      run_in_executor_with_context(session.read)

def fallback(lock, required):
  session = Store().session() if required else None
  with lock:
    if session is not None:
      session.read()

def local(lock):
  session = current()
  with lock:
    return session.identity() if session else None
""")
  violations = _lock_violations(_analyze([store, caller]))
  assert any("(lookup)" in hit and "requests.get" in hit for hit in violations)
  assert any("(fallback)" in hit and "requests.get" in hit for hit in violations)
  assert not any("(local)" in hit for hit in violations)


def test_lock_check_follows_local_clients_into_retries_and_closures():
  module = _Module("clients.py", """
import boto3
import httpx

def probe(lock):
  client = boto3.session.Session().client("s3")
  with lock:
    retry(lambda: client.list_objects_v2())

def fetch(lock):
  http = httpx.Client()
  client = http
  def read():
    return client.get(url)
  with lock:
    return read()

def local(lock):
  response = httpx.get(url)
  client = httpx.Client()
  def cached():
    client = response.json()
    return client.get("name")
  with lock:
    return cached()
""")
  violations = _lock_violations(_analyze([module]))
  assert any("(probe)" in hit and "client.list_objects_v2" in hit for hit in violations)
  assert any("(fetch)" in hit and "client.get" in hit for hit in violations)
  assert not any("(local)" in hit for hit in violations)


def _fact_entries(codebase=None):
  """Each Fact's computation and callback, where it is made: `Fact(compute, source=None, on_change=None)`, by position or
  keyword (the source is a name, not code). Each entry as the function it resolves from and the nodes a call of it
  runs: a lambda's body walked in place, a reference as a call of it, and a parameter of a nested factory as a call of
  each argument its enclosing function passes it."""
  _, functions, *_ = _codebase() if codebase is None else codebase
  for fn in functions:
    top = fn
    while top.parent is not None:
      top = top.parent
    queue_fact = top.node.name.endswith("_queue_facts")
    parameters = [arg.arg for arg in fn.node.args.args]
    for node in _own_nodes(fn.node):
      if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Fact"):
        continue
      for entry in [*node.args[:1], *node.args[2:3], *(k.value for k in node.keywords if k.arg in ("compute", "on_change"))]:
        if isinstance(entry, ast.Name) and entry.id in parameters and fn.parent is not None:
          position = parameters.index(entry.id)
          arguments = [call.args[position] for call in _own_nodes(fn.parent.node)
                       if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                       and call.func.id == fn.node.name and len(call.args) > position]
          for argument in arguments:
            yield (fn.parent, queue_fact, f"{fn.where} ({fn.name}: Fact {entry.id}={ast.unparse(argument)})",
                   [ast.Call(func=argument, args=[], keywords=[])])
          if arguments:
            continue
        nodes = list(ast.walk(entry.body)) if isinstance(entry, ast.Lambda) else [ast.Call(func=entry, args=[], keywords=[])]
        yield fn, queue_fact, f"{fn.where} ({fn.name}: Fact {ast.unparse(entry)})", nodes


def test_fact_entries_resolve():
  """The Fact tests follow each computation and callback from where it is made; one they cannot resolve to a function
  would pass them unchecked."""
  _, _, _, resolve_calls, *_ = _codebase()
  unresolved = [label for fn, _, label, nodes in _fact_entries()
                if len(nodes) == 1 and isinstance(nodes[0], ast.Call) and not resolve_calls(fn, nodes)]
  assert not unresolved, "Fact computations or callbacks the Fact tests cannot follow:\n" + "\n".join(unresolved)


def _fact_callback_violations(codebase) -> list[str]:
  _, _, _, resolve_calls, *_ = codebase
  violations = []

  def misuse(nodes, is_queue_fact):
    for call in nodes:
      if not isinstance(call, ast.Call):
        continue
      parts = _dotted(call.func)
      last = parts[-1] if parts else ""
      if last == "check" and isinstance(call.func, ast.Attribute) and not call.args and not call.keywords:
        yield f"checks '{'.'.join(parts)}()'"
      if is_queue_fact and (last in QUEUE_MUTATIONS or last.startswith("request_")):
        yield f"mutates queue via '{'.'.join(parts)}'"

  for fn, is_queue_fact, label, nodes in _fact_entries(codebase):
    violations.extend(f"{label}: {hit}" for hit in misuse(nodes, is_queue_fact))
    stack = [(callee, [callee.name]) for callee in resolve_calls(fn, nodes)]
    seen = {callee for callee, _ in stack}
    while stack:
      cur, path = stack.pop()
      if hits := list(misuse(_own_nodes(cur.node), is_queue_fact)):
        violations.extend(f"{label} -> {' -> '.join(path)}: {hit}" for hit in hits)
        continue
      for callee in resolve_calls(cur):
        if callee not in seen:
          seen.add(callee)
          stack.append((callee, [*path, callee.name]))
  return violations


def test_fact_callbacks_respect_lock_order_and_queue_facts_publish_only():
  """A Fact's computation and callback run under its lock: through all they call, they never check a Fact, and a queue
  fact's never mutate the queue or request either, only publish."""
  violations = _fact_callback_violations(_codebase())
  assert not violations, "Fact callback invariant violation:\n" + "\n".join(violations)


def test_queue_mutations_cover_every_emitting_queue_method():
  """Every QueueMixin method that calls a TaskQueue method reaching `_emit` must be in QUEUE_MUTATIONS so lock and
  queue-Fact checks never miss a new queue mutator."""
  modules, *_ = _codebase()
  by_path = {module.path: module for module in modules}
  task_queue_cls = next(node for node in by_path["utils/queue.py"].tree.body
                        if isinstance(node, ast.ClassDef) and node.name == "TaskQueue")
  queue_mixin_cls = next(node for node in by_path["services/manager/queue.py"].tree.body
                         if isinstance(node, ast.ClassDef) and node.name == "QueueMixin")

  calls_by_method = {
      method.name: {call.func.attr for call in ast.walk(method)
                    if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and isinstance(call.func.value, ast.Name) and call.func.value.id == "self"}
      for method in task_queue_cls.body if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef))
  }
  emitting = {"_emit"}
  while True:
    added = {name for name, callees in calls_by_method.items() if name not in emitting and callees & emitting}
    if not added:
      break
    emitting |= added

  mixin_mutators = {
      method.name
      for method in queue_mixin_cls.body if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef))
      for call in ast.walk(method)
      if isinstance(call, ast.Call) and _dotted(call.func) and _dotted(call.func)[:2] == ["self", "task_queue"]
      and _dotted(call.func)[-1] in emitting
  }
  assert mixin_mutators == QUEUE_MUTATIONS


def test_queue_mutation_checks_catch_non_enqueue_mutations():
  module = _Module("probe.py", """
class Probe:
  def locked_cancel(self, lock):
    with lock:
      Manager().cancel_task("probe")

  def locked_pause(self, lock):
    with lock:
      Manager().pause_tasks()

  def sample_queue_facts(self):
    def bad_cancel(current):
      self.cancel_tasks(key=("probe",))

    def bad_dispatch(current):
      self.dispatch_tick()

    def ok_publish(current):
      Updates().publish("feed", [current])

    return [Fact(self.task_snapshot, on_change=bad_cancel),
            Fact(self.task_snapshot, on_change=bad_dispatch),
            Fact(self.task_snapshot, on_change=ok_publish)]
""")
  analyzed = _analyze([module])
  lock_hits = _lock_violations(analyzed)
  assert any("(Probe.locked_cancel)" in hit and "'cancel_task'" in hit for hit in lock_hits)
  assert any("(Probe.locked_pause)" in hit and "'pause_tasks'" in hit for hit in lock_hits)

  fact_hits = _fact_callback_violations(analyzed)
  assert any("bad_cancel" in hit and "self.cancel_tasks" in hit for hit in fact_hits)
  assert any("bad_dispatch" in hit and "self.dispatch_tick" in hit for hit in fact_hits)
  assert not any("ok_publish" in hit for hit in fact_hits)


def test_fact_computations_and_callbacks_reach_no_external_io():
  _, functions, direct_io_calls, resolve_calls, *_ = _codebase()
  io_by_fn = {fn: hits for fn in functions if (hits := direct_io_calls(fn))}
  violations = []
  for fn, _, label, nodes in _fact_entries():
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


def _assigned(fn: _Function, expr: ast.AST | None) -> ast.AST | None:
  """A name's value when `fn` assigns it once, else the expression itself."""
  if not isinstance(expr, ast.Name):
    return expr
  values = [node.value for node in _own_nodes(fn.node) if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == expr.id for target in node.targets)]
  return values[0] if len(values) == 1 else expr


@cache
def _task_sites() -> list[tuple[str, frozenset[str], ast.AST | None, frozenset[str], list[_Function]]]:
  """Each enqueue site in the manager: where it is, the task names it can queue, its task expression, which of
  `SCOPE_BUILDERS` its scopes hold, and the functions its task runs. A request builder (a manager method returning
  `dict(task=<param>, key=..., name=<param>)`) is read at its callers, bound to its parameters, and holds the scopes its
  own body builds; a request made as `dict(task=self.<method>, key=...)` elsewhere, for `add_tasks`, is a site of its
  own."""
  _, functions, _, resolve_calls, _ = _codebase()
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

  def bodies(fn: _Function, task: ast.AST | None) -> list[_Function]:
    return resolve_calls(fn, [ast.Call(func=task, args=[], keywords=[])]) if task is not None else []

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
                      _scope_builders(_assigned(fn, keywords.get("scopes"))), bodies(fn, keywords["task"])))
      elif called in builders:
        parameters, task_parameter, name_parameter, scopes = builders[called]
        bound = {**dict(zip(parameters, node.args)), **keywords}
        task = bound.get(task_parameter)
        sites.append((f"{fn.module.path}:{node.lineno}", frozenset(_constant_names(bound.get(name_parameter))),
                      task, scopes, bodies(fn, task)))
  return sites


def test_tasks_a_request_cancels_are_coroutines():
  """The queue cancels only running coroutine tasks (`admit`), so a sync body named in a `cancels` of `PRECEDENCE`
  would be left running and its Stop or Delete would wait behind it instead of taking it over."""
  cancellable = {name for rule in PRECEDENCE.values() for name in rule.cancels}
  found, violations = set(), []
  for where, names, task, _, bodies in _task_sites():
    names &= cancellable
    if not names:
      continue
    found |= names
    if not bodies:
      violations.append(f"{where}: task of {sorted(names)} not resolved: {ast.unparse(task) if task else None}")
    for body in bodies:
      if not isinstance(body.node, ast.AsyncFunctionDef):
        violations.append(f"{where}: {sorted(names)} runs sync {body.name} ({body.where})")
  missing = cancellable - found
  assert not missing, f"No enqueue site found for tasks PRECEDENCE cancels: {sorted(missing)}"
  assert not violations, "Tasks a Stop or Delete cancels must be coroutines:\n" + "\n".join(violations)


def _model_locals(fn: _Function, model_classes: set[str], return_models: dict[str, set[str]]) -> set[str]:
  """Local and parameter names in `fn` (and enclosing scopes) that hold an ORM model instance."""
  held = _model_locals(fn.parent, model_classes, return_models) if fn.parent is not None else set()
  arguments = fn.node.args
  for arg in (*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs):
    if arg.annotation is not None:
      ann = ast.parse(arg.annotation.value, mode="eval").body if (
          isinstance(arg.annotation, ast.Constant) and isinstance(arg.annotation.value, str)) else arg.annotation
      if any(isinstance(n, ast.Name) and n.id in model_classes for n in ast.walk(ann)):
        held.add(arg.arg)
  model_collections: set[str] = set()
  for node in _own_nodes(fn.node):
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
      target, val = node.targets[0].id, node.value
      if isinstance(val, ast.Call):
        parts = _dotted(val.func)
        if parts and parts[0] in model_classes and (len(parts) == 1 or parts[-1] in ("get", "get_or_none", "get_by_id", "create")):
          held.add(target)
        elif parts and parts[-1] in return_models:
          held.add(target)
        elif any(isinstance(n, ast.Call) and (_dotted(n.func) or [""])[0] in model_classes
                 and (_dotted(n.func) or [""])[-1] == "select" for n in ast.walk(val)):
          model_collections.add(target)
    elif isinstance(node, ast.For) and isinstance(node.target, ast.Name):
      if ((isinstance(node.iter, ast.Name) and node.iter.id in model_collections)
              or any(isinstance(n, ast.Call) and (_dotted(n.func) or [""])[0] in model_classes
                     and (_dotted(n.func) or [""])[-1] == "select" for n in ast.walk(node.iter))):
        held.add(node.target.id)
  return held


def _free_names(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda) -> set[str]:
  """Names loaded in `node` that are neither parameters nor assigned locally inside it."""
  arguments = node.args
  bound = {arg.arg for arg in (*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs)}
  if arguments.vararg:
    bound.add(arguments.vararg.arg)
  if arguments.kwarg:
    bound.add(arguments.kwarg.arg)
  loaded: set[str] = set()
  body = [node.body] if isinstance(node, ast.Lambda) else list(node.body)
  for root in body:
    for child in ast.walk(root):
      if isinstance(child, ast.Name):
        if isinstance(child.ctx, ast.Store):
          bound.add(child.id)
        elif isinstance(child.ctx, ast.Load):
          loaded.add(child.id)
      elif isinstance(child, ast.ExceptHandler) and child.name:
        bound.add(child.name)
      elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        bound.add(child.name)
  return loaded - bound


def _dict_entries(fn: _Function, expr: ast.AST | None, seen: frozenset[str] = frozenset()
                  ) -> tuple[list[str], list[ast.AST], list[ast.AST]]:
  """Literal string keys, value expressions, and unresolved dynamic spreads of a dict expression in `fn`."""
  if expr is None or (isinstance(expr, ast.Constant) and expr.value is None):
    return [], [], []
  if isinstance(expr, ast.Name):
    if expr.id in seen:
      return [], [], []
    resolved = _assigned(fn, expr)
    if resolved is expr:
      return [], [], []
    return _dict_entries(fn, resolved, seen | {expr.id})
  keys: list[str] = []
  values: list[ast.AST] = []
  dynamic: list[ast.AST] = []
  if isinstance(expr, ast.Dict):
    for k, v in zip(expr.keys, expr.values):
      if k is None:
        sub_keys, sub_values, sub_dynamic = _dict_entries(fn, v, seen)
        keys.extend(sub_keys)
        values.extend(sub_values)
        dynamic.extend(sub_dynamic)
        if not sub_keys and not sub_values and not sub_dynamic and not (isinstance(v, ast.Dict) and not v.keys):
          if not (isinstance(v, ast.Name) and _assigned(fn, v) is v):
            dynamic.append(v)
      elif isinstance(k, ast.Constant) and isinstance(k.value, str):
        keys.append(k.value)
        values.append(v)
      else:
        dynamic.append(k)
        values.append(v)
  elif isinstance(expr, ast.IfExp):
    for branch in (expr.body, expr.orelse):
      sub_keys, sub_values, sub_dynamic = _dict_entries(fn, branch, seen)
      keys.extend(sub_keys)
      values.extend(sub_values)
      dynamic.extend(sub_dynamic)
  elif isinstance(expr, ast.BoolOp):
    for branch in expr.values:
      sub_keys, sub_values, sub_dynamic = _dict_entries(fn, branch, seen)
      keys.extend(sub_keys)
      values.extend(sub_values)
      dynamic.extend(sub_dynamic)
  elif isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id == "dict":
    for kw in expr.keywords:
      if kw.arg is not None:
        keys.append(kw.arg)
        values.append(kw.value)
      else:
        sub_keys, sub_values, sub_dynamic = _dict_entries(fn, kw.value, seen)
        keys.extend(sub_keys)
        values.extend(sub_values)
        dynamic.extend(sub_dynamic)
  return keys, values, dynamic


def _models(modules: list[_Module], functions: list[_Function]) -> tuple[set[str], dict[str, set[str]], set[str]]:
  """The model classes, the Manager functions annotated to return one (by name), and the models' backref names."""
  models_module = next(m for m in modules if m.path == "services/db/models.py")
  model_classes = {node.name for node in models_module.tree.body if isinstance(node, ast.ClassDef)}
  return_models: dict[str, set[str]] = {}
  for fn in functions:
    if fn.module.manager and fn.node.returns is not None:
      ann = ast.parse(fn.node.returns.value, mode="eval").body if (
          isinstance(fn.node.returns, ast.Constant) and isinstance(fn.node.returns.value, str)) else fn.node.returns
      found = {n.id for n in ast.walk(ann) if isinstance(n, ast.Name) and n.id in model_classes}
      if found:
        return_models[fn.node.name] = found
  backrefs = {keyword.value.value for node in ast.walk(models_module.tree) if isinstance(node, ast.Call)
              for keyword in node.keywords if keyword.arg == "backref" and isinstance(keyword.value, ast.Constant)}
  return model_classes, return_models, backrefs


def test_task_closures_and_params_carry_no_orm_models_or_content():
  """Tasks receive IDs and operational flags in `params` and frozen snapshots or editable content in `inputs`, never
  ORM model instances in `params`, `inputs`, or a nested task closure."""
  modules, functions, _, _, nested = _codebase()
  model_classes, return_models, _ = _models(modules, functions)

  builders: dict[str, list[str]] = {}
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
          builders[fn.node.name] = parameters

  checked_sites = 0
  violations: list[str] = []
  for fn in functions:
    if not fn.module.manager:
      continue
    model_vars = _model_locals(fn, model_classes, return_models)
    for node in _own_nodes(fn.node):
      if not isinstance(node, ast.Call):
        continue
      called = node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id if isinstance(node.func, ast.Name) else ""
      keywords = {k.arg: k.value for k in node.keywords if k.arg}
      if (called in ENQUEUE_CALLS or (called == "dict" and "key" in keywords)) and "task" in keywords:
        task_expr, params_expr, inputs_expr = keywords.get("task"), keywords.get("params"), keywords.get("inputs")
      elif called in builders:
        bound = {**dict(zip(builders[called], node.args)), **keywords}
        task_expr, params_expr, inputs_expr = bound.get("task"), bound.get("params"), bound.get("inputs")
      else:
        continue

      checked_sites += 1
      where = f"{fn.module.path}:{node.lineno}"
      if isinstance(task_expr, ast.Lambda):
        captured = _free_names(task_expr) & model_vars
        if captured:
          violations.append(f"{where}: task lambda captures ORM model(s) {sorted(captured)}")
      elif isinstance(task_expr, ast.Name):
        scope = fn
        while scope is not None:
          if (scope, task_expr.id) in nested:
            captured = _free_names(nested[(scope, task_expr.id)].node) & model_vars
            if captured:
              violations.append(f"{where}: nested task `{task_expr.id}` captures ORM model(s) {sorted(captured)}")
            break
          scope = scope.parent

      param_keys, param_values, dynamic_spreads = _dict_entries(fn, params_expr)
      for key in param_keys:
        if key not in TASK_PARAM_KEYS:
          violations.append(f"{where}: non-operational task param key {key!r} (move editable content/snapshots to inputs "
                            "or register an operational ID/flag in TASK_PARAM_KEYS)")
      for spread in dynamic_spreads:
        if (fn.module.path, _root_name(spread)) in DYNAMIC_PARAM_SPREAD_ALLOWLIST:
          continue
        if (fn.node.name in builders and isinstance(spread, ast.BoolOp)
                and all((isinstance(v, ast.Name) and v.id in builders[fn.node.name])
                        or (isinstance(v, ast.Dict) and not v.keys) for v in spread.values)):
          continue
        violations.append(f"{where}: dynamic task params spread `{ast.unparse(spread)}`")
      for label, values in (("params", param_values), ("inputs", _dict_entries(fn, inputs_expr)[1])):
        for val in values:
          if isinstance(val, ast.Name) and val.id in model_vars:
            violations.append(f"{where}: task {label} passes ORM model `{val.id}`")

  assert checked_sites > 0, "No manager enqueue sites found."
  assert not violations, "Task closures, params, and inputs must not carry ORM models or non-operational content:\n" + "\n".join(violations)


MATERIALIZERS = {"list", "tuple", "set", "frozenset", "sorted", "dict"}


def _lazy_query_loop_violations(modules: list[_Module], functions: list[_Function]) -> list[str]:
  """Loops in a coroutine that await while they step a query: over a model's `select` chain, a name bound to one, or
  a model instance's backref, not read into a collection first."""
  model_classes, return_models, backrefs = _models(modules, functions)

  def lazy(expr: ast.AST, models: set[str], queries: set[str]) -> bool:
    if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id in MATERIALIZERS:
      return False
    if isinstance(expr, ast.Name):
      return expr.id in queries
    if isinstance(expr, ast.Attribute) and expr.attr in backrefs and _root_name(expr) in models:
      return True
    return any(isinstance(node, ast.Call) and (_dotted(node.func) or [""])[0] in model_classes
               and (_dotted(node.func) or [""])[-1] == "select" for node in ast.walk(expr))

  violations = []
  for fn in functions:
    if not isinstance(fn.node, ast.AsyncFunctionDef):
      continue
    models, queries = _model_locals(fn, model_classes, return_models), set()
    for node in sorted(_own_nodes(fn.node), key=lambda node: (getattr(node, "lineno", 0), getattr(node, "col_offset", 0))):
      if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
        if lazy(node.value, models, queries):
          queries.add(node.targets[0].id)
      elif (isinstance(node, ast.For) and lazy(node.iter, models, queries)
            and any(isinstance(inner, (ast.Await, ast.AsyncFor, ast.AsyncWith)) for inner in _own_nodes(node))):
        violations.append(f"{fn.module.path}:{node.lineno} ({fn.name}): `for ... in {ast.unparse(node.iter)}` awaits")
  return violations


def test_no_await_while_a_query_is_stepped():
  """A coroutine never awaits inside a loop over a lazily stepped query: the open statement holds a read snapshot on
  the event loop's shared SQLite connection, and once another thread commits, every write on that connection fails
  at once (a stale snapshot is not retried by busy_timeout). Read the rows into a list first."""
  modules, functions, *_ = _codebase()
  violations = _lazy_query_loop_violations(modules, functions)
  assert not violations, "Read a query into a list before awaiting in its loop:\n" + "\n".join(violations)


def test_lazy_query_loop_check_catches_selects_bound_names_and_backrefs():
  models = _Module("services/db/models.py", """
class Worker(Model):
  pass

class Container(Model):
  worker = ForeignKeyField(Worker, backref="containers")
""")
  caller = _Module("services/manager/caller.py", """
async def chain():
  for worker in Worker.select(Worker.hostname).where(~Worker.removing):
    await probe(worker)

async def bound():
  rows = Worker.select()
  for row in rows:
    await probe(row)

async def backref(hostname):
  worker = Worker.get_or_none(Worker.hostname == hostname)
  for container in worker.containers:
    await mark(container)

async def read_first():
  for worker in list(Worker.select()):
    await probe(worker)

async def no_await():
  for worker in Worker.select():
    probe(worker)

def sync():
  for worker in Worker.select():
    probe(worker)
""")
  modules, functions, *_ = _analyze([models, caller])
  violations = _lazy_query_loop_violations(modules, functions)
  assert {hit.split(" ")[1] for hit in violations} == {"(chain):", "(bound):", "(backref):"}


def _unit_stops(body: _Function) -> tuple[list[str], set[str], bool]:
  """What a task body reaches, through the manager's calls and `begin_lifecycle`'s `prepare`: its commands on a worker
  that are not listings, the prefixes of the units it stops (`UNIT_OWNERS`' keys: `stop_leftovers` with a container
  stops its placement's, without one the stack's; `stop_worker_leftovers` stops stack, placement and build units) and
  whether it reaches `_attach_traefik`."""
  _, _, _, resolve_calls, nested = _codebase()
  commands, stopped, attaches, seen, stack = [], set(), False, set(), [body]
  while stack:
    fn = stack.pop()
    if fn in seen or fn.module.path == "services/tailscale.py" or fn.node.name in ("stop_leftovers", "stop_worker_leftovers"):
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
      elif called == "stop_worker_leftovers":
        stopped.update(("WORKER_UNIT", "UNIT_PREFIX", "BUILD_UNIT"))
      elif called == "_attach_traefik":
        attaches = True
      elif called == "stop_units":
        prefix = node.args[1] if len(node.args) > 1 else next((k.value for k in node.keywords if k.arg == "prefix"), None)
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
  for where, names, task, scopes, bodies in _task_sites():
    for body in bodies:
      _, stopped, _ = _unit_stops(body)
      for prefix in stopped:
        checked.add(prefix)
        if not {UNIT_OWNERS[prefix], "worker_scope"} & scopes:
          violations.append(f"{where}: {body.name} ({body.where}) stops {prefix} units holding {sorted(scopes) or 'no scope'}")
  assert checked == set(UNIT_OWNERS), f"No task found stopping {sorted(set(UNIT_OWNERS) - checked)} units."
  assert not violations, "Tasks must hold the scope that owns the units they stop:\n" + "\n".join(violations)


def test_placement_writers_stop_their_leftovers():
  """A unit a cancel couldn't stop is contained only by the next writer of its placement stopping what earlier work
  there left running (`stop_leftovers` with the container) before its runtime, volume or network steps, by every
  `worker_scope` writer stopping all leftover worker, placement and build units (`stop_worker_leftovers`), and by every
  writer holding a worker's build lock stopping its leftover build units (`stop_units(hostname, BUILD_UNIT)`). Reached,
  not ordered: where the stop comes in the body is the body's, `begin_lifecycle`'s `prepare` included."""
  checked, checked_worker, checked_build, violations = set(), set(), set(), []
  for where, names, task, scopes, bodies in _task_sites():
    if not scopes:
      continue
    if not bodies:
      violations.append(f"{where}: task of {sorted(names)} not resolved: {ast.unparse(task) if task else None}")
    for body in bodies:
      commands, stopped, _ = _unit_stops(body)
      stops = "placement" in stopped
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
      if "worker_scope" in scopes and commands:
        checked_worker.add(body.name)
        missing_worker = {"WORKER_UNIT", "UNIT_PREFIX", "BUILD_UNIT"} - stopped
        if missing_worker:
          violations.append(f"{where}: {body.name} ({body.where}) runs {', '.join(sorted(set(commands)))} without stopping "
                            f"whole-worker leftovers ({', '.join(sorted(missing_worker))})")
  assert checked, "No task holding a placement_scope was found."
  assert checked_worker, "No task holding a worker_scope was found."
  assert checked_build, "No task holding a build_scope was found."
  assert not violations, "Placement writers must stop their leftovers:\n" + "\n".join(violations)


def test_no_queue_readers_read_identity_from_params():
  """Queue readers identify a task by its key, scopes or name, never its `params`, which only its body reads (as
  arguments): nothing outside `utils/queue.py` reads a task's `params`."""
  modules, *_ = _codebase()
  violations = []
  for m in modules:
    if m.path == "utils/queue.py":
      continue
    for node in ast.walk(m.tree):
      if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and node.slice.value == "params":
        violations.append(f"{m.path}:{node.lineno}: reads ['params']")
      elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get"
            and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "params"):
        violations.append(f"{m.path}:{node.lineno}: reads .get('params')")
  assert not violations, "Queue readers must read identity from key/scope/name, never params:\n" + "\n".join(violations)


def _topic_loaders() -> list[_Function]:
  """Each pushed topic's loader (`Topic(<loader>, …)` in `routes/`), as a function of its module."""
  modules, *_ = _codebase()
  loaders = []
  for module in modules:
    if not module.name.startswith("routes/"):
      continue
    for node in ast.walk(module.tree):
      if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Topic" and node.args:
        loader = node.args[0]
        body = loader.body if isinstance(loader, ast.Lambda) else ast.Call(func=loader, args=[], keywords=[])
        arguments = loader.args if isinstance(loader, ast.Lambda) else ast.arguments(
            posonlyargs=[], args=[], kwonlyargs=[], kw_defaults=[], defaults=[])
        function = ast.FunctionDef(name=f"<topic {ast.unparse(loader)}>", args=arguments, body=[ast.Return(body)],
                                   decorator_list=[], lineno=node.lineno)
        loaders.append(_Function(module, function))
  return loaders


def test_no_sync_external_io_in_routes_middleware_or_info():
  _, functions, direct_io_calls, resolve_calls, *_ = _codebase()
  io_by_fn = {fn: hits for fn in functions if (hits := direct_io_calls(fn))}
  loaders = _topic_loaders()
  assert len(loaders) >= 11, f"Expected the TOPICS loaders of routes/updates.py, found {len(loaders)}."
  entries = [
      fn for fn in functions
      if fn.module.name.startswith("routes/")
      or fn.module.name in ("api", "api_ingest", "api_health")
      or (fn.module.name == "services/manager/platform" and fn.node.name == "info")
      or (fn.module.manager and fn.owner and fn.parent is None and fn.node.name.startswith("request_"))
  ] + loaders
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
  assert not violations, "Sync external I/O reachable from routes, middleware, GET /api, or request_* admission:\n" \
      + "\n".join(violations)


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


def _served_apps() -> list[tuple[str, object]]:
  """The apps `main.py` serves (the first argument of each `uvicorn.Config`), each imported as `main.py` imports it."""
  modules, *_ = _codebase()
  main = next(module for module in modules if module.name == "main")
  served = []
  for node in ast.walk(main.tree):
    if isinstance(node, ast.Call) and _dotted(node.func) == ["uvicorn", "Config"] and isinstance(node.args[0], ast.Name):
      module, _, name = main.imports[node.args[0].id].rpartition("/")
      served.append((f"main.py:{node.lineno} {node.args[0].id}", getattr(importlib.import_module(module.replace("/", ".")), name)))
  return served


def test_every_served_app_refuses_other_sites():
  """Every server the manager runs is behind `RefuseOtherSites`, the single owner of origin checks: as an ASGI wrapper
  somewhere along its `.app` chain, or as a middleware of the app."""
  from utils.api import RefuseOtherSites

  def refuses(app) -> bool:
    while app is not None:
      if isinstance(app, RefuseOtherSites) or any(m.cls is RefuseOtherSites for m in getattr(app, "user_middleware", ())):
        return True
      app = getattr(app, "app", None)
    return False

  served = _served_apps()
  assert len({id(app) for _, app in served}) >= 4, f"Expected the main, redirect, ingest and health apps, found {served}."
  violations = [where for where, app in served if not refuses(app)]
  assert not violations, "Served apps must be behind RefuseOtherSites:\n" + "\n".join(violations)


# Modules of pure rules and codecs: they decide from explicit facts or check values, so importing or calling them never
# reaches a client, a singleton's memory, the queue or the pushed updates. `decisions.py` and `values/` don't touch the
# database either.
PURE_MODULES = re.compile(r"services/[a-z_]+/decisions|services/db/(models|fields|encryption)|values/[a-z_]+")
IMPURE_IMPORTS = re.compile(r"(httpx|requests|boto3|botocore|asyncssh|acme|dns|socket|subprocess|scheduler|services/manager"
                            r"|utils/queue|utils/executor|services/updates)(/|$)")
NO_DB_IMPORTS = re.compile(r"(peewee|playhouse|services/db/models)(/|$)")


def test_pure_modules_reach_no_client_singleton_queue_or_updates():
  """The pure modules import no client library, the Manager, the queue, the executor or the pushed updates, and import
  or call no singleton (a `Base` subclass); `decisions.py` and `values/` import no database model or Peewee."""
  modules, *_ = _codebase()
  singletons = {node.name for module in modules for node in module.tree.body if isinstance(node, ast.ClassDef)
                and any(isinstance(base, ast.Name) and base.id == "Base" for base in node.bases)}
  pure = [module for module in modules if PURE_MODULES.fullmatch(module.name)]
  assert len(pure) >= 9, f"Expected the decisions, db codec and values modules, found {[m.name for m in pure]}."
  violations = []
  for module in pure:
    no_db = not module.name.startswith("services/db/")
    for local, target in module.imports.items():
      if IMPURE_IMPORTS.match(target) or (no_db and NO_DB_IMPORTS.match(target)):
        violations.append(f"{module.path}: imports {target.replace('/', '.')}")
      elif target.rsplit("/", 1)[-1] in singletons:
        violations.append(f"{module.path}: imports the singleton {target.replace('/', '.')} as {local}")
    for node in ast.walk(module.tree):
      if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in singletons:
        violations.append(f"{module.path}:{node.lineno}: calls the singleton {node.func.id}()")
  assert not violations, "Pure modules must stay pure:\n" + "\n".join(violations)


MODEL_IMPORTS = re.compile(r"(peewee|playhouse/sqlite_ext|services/db/fields|utils/common)/[A-Za-z_]+")


def test_models_declare_schema_codecs_and_constraints_only():
  """`services/db/models.py` declares the schema, its codecs and constraints: it imports only Peewee, the field codecs
  and the clock, opens no database at import (`SqliteDatabase(None)`), and holds no method but `BaseModel.save`'s
  timestamp, so no save hook or signal reaches another resource."""
  modules, functions, *_ = _codebase()
  [models] = [module for module in modules if module.name == "services/db/models"]
  violations = [f"imports {target.replace('/', '.')}" for target in models.imports.values() if not MODEL_IMPORTS.fullmatch(target)]
  violations += [f"{fn.where}: {fn.name}" for fn in functions if fn.module is models and fn.name != "BaseModel.save"]
  violations += [f"{models.path}:{node.lineno}: {ast.unparse(node)}" for node in ast.walk(models.tree)
                 if isinstance(node, ast.Call) and _dotted(node.func)[-1:] == ["SqliteDatabase"]
                 and ast.unparse(node) != "SqliteDatabase(None)"]
  assert not violations, "Models declare schema, codecs and constraints only:\n" + "\n".join(violations)


def test_no_wildcard_imports():
  """Every import names what it takes, so the import-boundary checks see it."""
  modules, *_ = _codebase()
  violations = [f"{m.path}: from {base.replace('/', '.')} import *" for m in modules for base in m.wildcards]
  assert not violations, "Name what is imported:\n" + "\n".join(violations)


def test_only_main_starts_the_scheduler_and_only_the_manager_enqueues():
  """`main.py` alone imports `scheduler`, whose triggers call the Manager's `request_*`; the queue is the Manager's: no
  module outside `services/manager/` and `utils/queue.py` makes a `TaskQueue` or adds a task to one."""
  modules, *_ = _codebase()
  violations = []
  for module in modules:
    if module.name != "main":
      violations.extend(f"{module.path}: imports {target}" for target in module.imports.values()
                        if target == "scheduler" or target.startswith("scheduler/"))
    if module.manager or module.name == "utils/queue":
      continue
    for node in ast.walk(module.tree):
      if isinstance(node, ast.Call) and (_dotted(node.func) or [""])[-1] in (*ENQUEUE_CALLS, "TaskQueue"):
        violations.append(f"{module.path}:{node.lineno}: {ast.unparse(node.func)}")
  assert not violations, "The scheduler belongs to main.py and the queue to the Manager:\n" + "\n".join(violations)


ROUTE_FORBIDDEN_IMPORTS = re.compile(rf"({'|'.join(sorted(CLIENT_LIBS))}|peewee|playhouse|services/db/(models|database|writes)"
                                     r"|services/s3|services/cloudflare|services/tailscale|services/certs)(/|$)")


def test_routes_import_no_models_or_external_clients():
  """Routes hold no policy: they call a command, a lookup or the Manager, so they import no database model, connection
  or write helper, no client library and none of the external clients (S3, Cloudflare, Tailscale, certificates), whose
  admission and lookups are the services'."""
  modules, *_ = _codebase()
  routes = [module for module in modules if module.name.startswith("routes/")]
  assert routes, "No route module found."
  violations = [f"{module.path}: imports {target.replace('/', '.')}" for module in routes
                for target in module.imports.values() if ROUTE_FORBIDDEN_IMPORTS.match(target)]
  assert not violations, "Routes must not import models or external clients:\n" + "\n".join(violations)


PEEWEE_WRITES = {"save", "create", "delete_instance", "execute", "insert_many", "bulk_create", "bulk_update", "get_or_create"}


def _in_write(fn: _Function, node: ast.AST) -> bool:
  """Whether `node` is inside a `with write():` (or `.atomic(…)`) block of `fn`."""
  for block in ast.walk(fn.node):
    if isinstance(block, ast.With) and any(ast.unparse(item.context_expr) == "write()" or "atomic(" in ast.unparse(item.context_expr)
                                           for item in block.items):
      if any(node is child for stmt in block.body for child in ast.walk(stmt)):
        return True
  return False


def test_commands_write_in_their_transaction_and_intent_is_recorded_by_the_task():
  """A resource command writes in its own transaction: a Peewee write in `services/*/commands.py` is inside `with
  write():`, or in a private helper (`_name`) that is only called inside one. Task-lifetime intent is recorded by the
  task as its first step: `record_intent` is never reached from a `request_*` or a function that enqueues."""
  _, functions, _, resolve_calls, _ = _codebase()
  commands = [fn for fn in functions if re.fullmatch(r"services/[a-z_]+/commands", fn.module.name) and fn.parent is None]
  helpers = {(fn.module.name, fn.node.name) for fn in commands if fn.node.name.startswith("_") and any(
      isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in PEEWEE_WRITES
      for node in _own_nodes(fn.node))}
  violations = []
  for fn in commands:
    for node in _own_nodes(fn.node):
      if not isinstance(node, ast.Call):
        continue
      called = (_dotted(node.func) or [""])[-1]
      if called in PEEWEE_WRITES and isinstance(node.func, ast.Attribute) and not fn.node.name.startswith("_") \
              and not _in_write(fn, node):
        violations.append(f"{fn.where} ({fn.name}): {ast.unparse(node.func)} outside `with write():`")
      if ((fn.module.name, called) in helpers and isinstance(node.func, ast.Name) and not fn.node.name.startswith("_")
              and not _in_write(fn, node)):
        violations.append(f"{fn.where} ({fn.name}): calls the writing helper {called} outside `with write():`")

  def records_intent(fn):
    return any(isinstance(node, ast.Call) and (_dotted(node.func) or [""])[-1] == "record_intent"
               for node in _own_nodes(fn.node))

  for fn in functions:
    own = [node for node in _own_nodes(fn.node) if isinstance(node, ast.Call)]
    if not (fn.node.name.startswith("request_") or any((_dotted(node.func) or [""])[-1] in ENQUEUE_CALLS for node in own)):
      continue
    seen, stack = {fn}, [(fn, [fn.name])]
    while stack:
      cur, path = stack.pop()
      if records_intent(cur):
        violations.append(f"{fn.where} ({' -> '.join(path)}): records intent where a task is requested")
        continue
      for callee in resolve_calls(cur):
        if callee not in seen:
          seen.add(callee)
          stack.append((callee, [*path, callee.name]))
  assert helpers, "No writing command helper found."
  assert not violations, "Commands must write in their transaction, and intent is the task's:\n" + "\n".join(violations)


def _reads_config(expr: ast.AST | None) -> bool:
  return expr is not None and any(isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                                  and node.value.id == "config" for node in ast.walk(expr))


def _import_time_nodes(body):
  """The nodes a module's statements run at import: not the bodies of its functions, lambdas or classes (a class body
  is checked on its own), but a decorator's arguments."""
  stack = list(body)
  while stack:
    node = stack.pop()
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
      stack.extend(node.decorator_list)
      continue
    if isinstance(node, ast.Lambda):
      continue
    yield node
    stack.extend(ast.iter_child_nodes(node))


def test_settings_are_read_where_they_are_used():
  """A setting is read as `config.NAME` where it is used, so a test's override takes effect: never imported by name,
  bound as a default argument, held as a class attribute or read at import. A route's `Annotated[…, Query(…)]` bound is
  FastAPI's validation, which needs a value at definition, and `IMPORT_CONFIG_ALLOWLIST` names what is built at import."""
  modules, functions, *_ = _codebase()
  violations = [f"{m.path}: imports {target.replace('/', '.')}" for m in modules if m.name != "config"
                for target in m.imports.values() if target.startswith("config/")]
  for fn in functions:
    arguments = fn.node.args
    positional = [*arguments.posonlyargs, *arguments.args]
    pairs = [*zip(positional[len(positional) - len(arguments.defaults):], arguments.defaults),
             *zip(arguments.kwonlyargs, arguments.kw_defaults)]
    for arg, default in pairs:
      query = arg.annotation is not None and any(isinstance(node, ast.Call) and _dotted(node.func)[-1:] == ["Query"]
                                                 for node in ast.walk(arg.annotation))
      if _reads_config(default) and not query:
        violations.append(f"{fn.where} ({fn.name}): {arg.arg}={ast.unparse(default)}")
  for m in modules:
    for cls in (node for node in ast.walk(m.tree) if isinstance(node, ast.ClassDef)):
      for stmt in cls.body:
        if isinstance(stmt, (ast.Assign, ast.AnnAssign)) and _reads_config(stmt.value):
          violations.append(f"{m.path}:{stmt.lineno} ({cls.name}): {ast.unparse(stmt)}")
    if m.name == "config":
      continue
    for node in _import_time_nodes(m.tree.body):
      if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "config"
              and (m.path, node.attr) not in IMPORT_CONFIG_ALLOWLIST):
        violations.append(f"{m.path}:{node.lineno}: config.{node.attr} read at import")
  assert not violations, "Read settings as config.NAME where they are used:\n" + "\n".join(violations)


def test_external_clients_retry_only_through_utils_retry():
  """Retries are `utils.retry`'s, on the failures `is_transient` takes as clearing by themselves: a botocore `Config`
  turns botocore's own off (`retries={"total_max_attempts": 1}`), every S3 client is built from `client_kwargs`,
  whose config does, and no other client is given retries of its own (`retries=`, `max_retries=`)."""
  modules, *_ = _codebase()
  violations = []
  for m in modules:
    for node in ast.walk(m.tree):
      if not isinstance(node, ast.Call):
        continue
      called = (_dotted(node.func) or [""])[-1]
      keywords = {k.arg: k.value for k in node.keywords if k.arg}
      if called == "Config" and m.imports.get("Config") == "botocore/config/Config":
        retries = keywords.get("retries")
        if retries is None or ast.unparse(retries) != "{'total_max_attempts': 1}":
          violations.append(f"{m.path}:{node.lineno}: botocore Config without retries={{'total_max_attempts': 1}}")
      elif called in ("retries", "max_retries") or {"retries", "max_retries"} & set(keywords):
        violations.append(f"{m.path}:{node.lineno}: {ast.unparse(node.func)} given retries of its own")
      elif called == "client" and "boto3" in ast.unparse(node.func):
        spread = [k.value for k in node.keywords if k.arg is None]
        if not spread or not all(isinstance(value, ast.Name) and value.id == "kwargs"
                                 or (isinstance(value, ast.Call) and _dotted(value.func)[-1:] == ["client_kwargs"])
                                 for value in spread):
          violations.append(f"{m.path}:{node.lineno}: an S3 client not built from client_kwargs")
  assert not violations, "External clients retry only through utils.retry:\n" + "\n".join(violations)


def test_manager_mixins_take_worker_and_container_questions_from_their_owners():
  """A Manager mixin owns workflows: whether a worker can be acted on is `services/workers/state.py`'s (`is_workable`),
  and a `request_*` admits from a container's decided refusals in `services/containers/decisions.py`, never by reading
  a view's headline or status itself."""
  _, functions, *_ = _codebase()
  violations = []
  for fn in functions:
    if not fn.module.manager:
      continue
    admission = (fn.parent or fn).node.name.startswith("request_")
    for node in _own_nodes(fn.node):
      if isinstance(node, ast.Call) and (_dotted(node.func) or [""])[-1] == "workable":
        violations.append(f"{fn.where} ({fn.name}): workable(...) recomposed from raw facts")
      elif (admission and isinstance(node, ast.Attribute) and node.attr in ("headline", "status")
            and isinstance(node.value, ast.Attribute) and node.value.attr == "view"):
        violations.append(f"{fn.module.path}:{node.lineno} ({fn.name}): admits by reading {ast.unparse(node)}")
  assert not violations, "Manager mixins take decided questions from their owners:\n" + "\n".join(violations)


def test_worker_commands_quote_joined_paths_and_scripts_are_executable_only_by_their_owner():
  """A command run on a worker that removes paths joined from names (a listing's, which a worker could plant) quotes
  each (`shlex.quote`), and a script synced to a worker gets mode `0o700` (Tailscale SSH ignores directory modes)."""
  _, functions, *_ = _codebase()
  violations = []
  for fn in functions:
    for node in _own_nodes(fn.node):
      if not isinstance(node, ast.Call):
        continue
      called = (_dotted(node.func) or [""])[-1]
      if called == "exec_command" and len(node.args) >= 2 and "rm " in ast.unparse(node.args[1]):
        for join in ast.walk(node.args[1]):
          if (isinstance(join, ast.Call) and _dotted(join.func)[-1:] == ["join"] and join.args
                  and isinstance(join.args[0], ast.GeneratorExp)
                  and _dotted(getattr(join.args[0].elt, "func", ast.Constant(None)))[-1:] != ["quote"]):
            violations.append(f"{fn.where} ({fn.name}): rm of joined paths not each shlex.quote'd")
      elif called == "sync_file" and len(node.args) >= 3 and ".sh" in ast.unparse(node.args[2]):
        mode = next((k.value for k in node.keywords if k.arg == "mode"), None)
        if not (isinstance(mode, ast.Constant) and mode.value == 0o700):
          violations.append(f"{fn.where} ({fn.name}): script {ast.unparse(node.args[2])} synced without mode=0o700")
  assert not violations, "Worker commands must quote joined paths and scripts be 0o700:\n" + "\n".join(violations)


UI_TEXT_FORBIDDEN = re.compile(
    r"\b(queued|initiat\w*|worker stack|tasks?|try again|please|first|retry)\b|"
    r"(?:^|[.!?:]\s+)(?:restart|reboot|redeploy|run|enable|disable|configure|remove|delete|stop|start|open|wait for)\s+",
    re.IGNORECASE)
UI_HINT = re.compile(r"(?:^|[.!?:]\s+)(?:choose|specify|fill in|enter|send|use|should be in format)\s+", re.IGNORECASE)
UI_ERRORS = {"ValueError", "LookupError", "Conflict"}


def _ui_messages(module: _Module):
  """Check the literal parts of messages, including a reason assembled before the raise."""
  if module.path.endswith("/decisions.py"):
    docstrings = {node.body[0].value for node in ast.walk(module.tree)
                  if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                  and node.body and isinstance(node.body[0], ast.Expr)}
    for node in ast.walk(module.tree):
      if node not in docstrings and isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.lineno, node.value
    return
  for scope in ast.walk(module.tree):
    if not isinstance(scope, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef)):
      continue
    nodes = list(_own_nodes(scope))
    assigned = defaultdict(list)
    for node in nodes:
      if isinstance(node, ast.Assign):
        for target in node.targets:
          if isinstance(target, ast.Name):
            assigned[target.id].append(node.value)
    texts = [value for name in ("REFUSALS", "_REFUSALS") for value in assigned[name]]
    for node in nodes:
      if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call) and (_dotted(node.exc.func) or [""])[-1] in UI_ERRORS:
        texts.extend(node.exc.args)
    while texts:
      for part in ast.walk(texts.pop()):
        if isinstance(part, ast.Name):
          texts.extend(assigned.pop(part.id, []))
        elif isinstance(part, ast.Constant) and isinstance(part.value, str):
          yield part.lineno, part.value


def test_errors_and_refusals_are_plain_ui_text():
  """A `ValueError`, `LookupError` or `Conflict` and a refusal a `decisions.py` returns reach the UI as they are: they
  say plainly what isn't allowed, in people's terms, without Sage internals (the queue's tasks, a worker stack), a
  remedy or a database `table.column`. `utils/queue.py`'s errors are a caller's programming errors."""
  modules, *_ = _codebase()
  violations = []
  for m in modules:
    if m.path == "utils/queue.py":
      continue
    for line, text in _ui_messages(m):
      if found := UI_TEXT_FORBIDDEN.search(text):
        violations.append(f"{m.path}:{line}: '{found[0]}' in {text}")
      elif UI_HINT.search(text):
        logging.warning("%s:%s: review input hint: %s", m.path, line, text)
    if m.path == "services/db/fields.py" and "_meta.table_name" in m.source:
      violations.append(f"{m.path}: a field's error names its table")
  assert not violations, "Errors and refusals the UI shows must be plain text:\n" + "\n".join(violations)


def test_operational_remedies_are_detected_in_assigned_messages_and_refusal_tables():
  module = _Module("commands.py", """
REFUSALS = {"busy": "Busy. Restart the worker."}
def check(name):
  reason = f"{name} is unavailable. Run the setup again."
  raise Conflict(reason)
""")
  assert {line for line, text in _ui_messages(module) if UI_TEXT_FORBIDDEN.search(text)} == {2, 4}
  assert not UI_TEXT_FORBIDDEN.search("Enter a valid URL.")


def test_independent_follow_up_requests_are_checked_without_order():
  """The manager doubles record independent requests. Queue snapshots and event histories have their own order."""
  def recorder(node):
    return isinstance(node, ast.Attribute) and node.attr in {"requested", "forced"}

  violations = []
  for path in (APP_DIR / "tests/services/manager").glob("test_*.py"):
    for assertion in ast.walk(ast.parse(path.read_text())):
      if not isinstance(assertion, ast.Assert):
        continue
      for node in ast.walk(assertion.test):
        if isinstance(node, ast.Subscript) and recorder(node.value):
          violations.append(f"{path.name}:{node.lineno}: {ast.unparse(node)}")
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], (ast.Eq, ast.NotEq)):
          left, right = node.left, node.comparators[0]
          if recorder(right):
            left, right = right, left
          if recorder(left) and (isinstance(right, ast.Name) or (isinstance(right, ast.List) and len(right.elts) > 1)):
            violations.append(f"{path.name}:{node.lineno}: {ast.unparse(node)}")
  assert not violations, "Compare independent requests with sorted() or Counter:\n" + "\n".join(violations)


MIGRATION_MODULES = re.compile(r"services/(db|logs|metrics)/migrations/[a-z0-9_]+")
MIGRATION_ALLOWED_SERVICES = re.compile(r"services/db/migrator(/|$)|services/(db|logs|metrics)/migrations/")


def test_migrations_are_pure_sql_and_side_stores_disposable():
  """A migration step works on the file's own tables in SQL: it imports no service, model or client (the migrator and
  its own package aside), so it never depends on the latest models. Only `data.db` can halt the boot: every other
  store migrates with `disposable=True`, recreated empty when its migration fails."""
  modules, *_ = _codebase()
  steps = [m for m in modules if MIGRATION_MODULES.fullmatch(m.name)]
  assert len(steps) >= 10, f"Expected the migration modules, found {[m.name for m in steps]}."
  violations = [f"{m.path}: imports {target.replace('/', '.')}" for m in steps for target in m.imports.values()
                if (target.startswith("services/") and not MIGRATION_ALLOWED_SERVICES.match(target))
                or target.split("/")[0] in CLIENT_LIBS]
  stores = 0
  for m in modules:
    if m.name.startswith("services/db/"):
      continue
    for node in ast.walk(m.tree):
      if isinstance(node, ast.Call) and _dotted(node.func)[-1:] == ["migrate"]:
        stores += 1
        if not any(k.arg == "disposable" and isinstance(k.value, ast.Constant) and k.value.value is True for k in node.keywords):
          violations.append(f"{m.path}:{node.lineno}: migrate(...) without disposable=True")
  assert stores >= 4, f"Expected the side stores' migrate calls, found {stores}."
  assert not violations, "Migrations must be pure SQL and side stores disposable:\n" + "\n".join(violations)


def test_manager_temp_files_stay_in_its_temp_dir():
  """The manager's temp files go under `config.TMP_DIR`, never the system's: every `tempfile` call names it as its
  `dir`, and no `/tmp` path is written."""
  modules, *_ = _codebase()
  violations, made = [], 0
  for m in modules:
    names = {local for local, target in m.imports.items() if target == "tempfile" or target.startswith("tempfile/")}
    for node in ast.walk(m.tree):
      if isinstance(node, ast.Call) and (_dotted(node.func) or [""])[0] in names:
        made += 1
        folder = next((k.value for k in node.keywords if k.arg == "dir"), None)
        if folder is None or "config.TMP_DIR" not in ast.unparse(folder):
          violations.append(f"{m.path}:{node.lineno}: {ast.unparse(node.func)} without dir=config.TMP_DIR")
  assert made, "No tempfile call found."
  violations += [f"{m.path}:{node.lineno}: {node.value!r}" for m in modules if m.name != "config" for node in ast.walk(m.tree)
                 if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("/tmp")]
  assert not violations, "Put manager temp files in config.TMP_DIR:\n" + "\n".join(violations)


# Where a server may listen on an address of its own: the health check answers on every interface, as Docker's check
# reaches it; every other listener's address is `config`'s.
BIND_LITERAL_ALLOWLIST = {("main.py", "0.0.0.0")}


def test_listen_addresses_are_configs_and_the_scheduler_tick_is_async():
  """Inbound tailnet traffic lands on 127.0.0.1, so a listener's address is chosen in `config.py` (internal ones on
  127.0.0.2), never written elsewhere; and the scheduler's `dispatch_tick` stays a coroutine, run on the event loop."""
  modules, *_ = _codebase()
  violations = [f"{m.path}:{node.lineno}: {node.value!r}" for m in modules if m.name != "config" for node in ast.walk(m.tree)
                if isinstance(node, ast.Constant) and node.value in ("0.0.0.0", "127.0.0.1")
                and (m.path, node.value) not in BIND_LITERAL_ALLOWLIST]
  scheduler = next(m for m in modules if m.name == "scheduler")
  tick = next(node for node in scheduler.tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
              and node.name == "dispatch_tick")
  if not isinstance(tick, ast.AsyncFunctionDef):
    violations.append(f"scheduler.py:{tick.lineno}: dispatch_tick is not async")
  assert not violations, "Listen addresses belong to config.py and dispatch_tick stays async:\n" + "\n".join(violations)


def test_random_ids_are_not_sliced():
  """Durable random ids (`new_id`, `uuid4`) keep their full width — never slice them down to a shorter prefix."""
  modules, *_ = _codebase()
  violations = []
  for m in modules:
    for node in ast.walk(m.tree):
      if isinstance(node, ast.Subscript):
        for inner in ast.walk(node.value):
          if isinstance(inner, ast.Call):
            dotted = _dotted(inner.func)
            if dotted and dotted[-1] in ("new_id", "uuid4"):
              violations.append(f"{m.path}:{node.lineno}: {ast.unparse(node)}")
              break
  assert not violations, "Keep random ids at full width instead of slicing them:\n" + "\n".join(violations)


def test_deployment_authority_is_checked_by_the_container_owner():
  """Manager reads applied builds through the container owner (never `applied.build` directly), and runtime
  `deployment_id` equality checks go through `runs_deployment` in `services/containers/decisions.py`."""
  modules, *_ = _codebase()
  violations = []
  for m in modules:
    if m.path.startswith("services/manager/"):
      for node in ast.walk(m.tree):
        if isinstance(node, ast.Attribute) and node.attr == "build" and isinstance(node.value, ast.Attribute) and node.value.attr == "applied":
          violations.append(f"{m.path}:{node.lineno}: {ast.unparse(node)}")
    for item in m.tree.body:
      if m.path == "services/containers/decisions.py" and isinstance(item, ast.FunctionDef) and item.name == "runs_deployment":
        continue
      for node in ast.walk(item):
        if isinstance(node, ast.Compare) and any(isinstance(op, (ast.Eq, ast.NotEq)) for op in node.ops):
          if any(isinstance(operand, ast.Attribute) and operand.attr == "deployment_id" for operand in (node.left, *node.comparators)):
            violations.append(f"{m.path}:{node.lineno}: {ast.unparse(node)}")
  assert not violations, "Route applied-build reads and deployment_id checks through services/containers/decisions.py:\n" + "\n".join(violations)


def test_commit_links_come_from_build_rows():
  """Build commit links read `row.repo` from the Build row, never mutable `application.repo`."""
  modules, *_ = _codebase()
  violations = []
  for m in modules:
    for node in ast.walk(m.tree):
      if isinstance(node, ast.Call) and (_dotted(node.func) or [""])[-1] == "commit_url" and node.args:
        repo_arg = ast.unparse(node.args[0])
        if "row.repo" not in repo_arg:
          violations.append(f"{m.path}:{node.lineno}: commit_url({repo_arg}, ...)")
  assert not violations, "Pass build-owned row.repo to commit_url:\n" + "\n".join(violations)


SUPPRESSED_SHELL_ERROR = re.compile(r"2>/dev/null|\|\|\s*true\b|;\s*true\b|\|\|\s*echo\b")
# Cleanup, optional stray-file listings, and probes whose exit code is checked and falls back to explicit absence
# verification (suppressing stderr only so `exec_command`'s merged stdout listing stays clean).
SUPPRESSED_SHELL_ALLOWED = {
    ("services/containers/placement.py", "_scan_volume_commands"),
    ("services/containers/placement.py", "list_volume_commands"),
    ("services/manager/workers.py", "WorkersMixin._attach_traefik"),
    ("services/workers/rendering.py", "traefik_files_command"),
}


def test_worker_reads_do_not_suppress_failures():
  """Worker shell reads must not swallow stderr or force exit 0 / sentinel output (`2>/dev/null`, `|| true`,
  `; true`, `|| echo`), which turns read failures into silent absence."""
  _, functions, *_ = _codebase()
  violations = []
  for fn in functions:
    if (fn.module.path, fn.name) in SUPPRESSED_SHELL_ALLOWED:
      continue
    for node in _own_nodes(fn.node):
      if isinstance(node, ast.Constant) and isinstance(node.value, str) and SUPPRESSED_SHELL_ERROR.search(node.value):
        violations.append(f"{fn.module.path}:{node.lineno} ({fn.name}): {node.value.strip()!r}")
  assert not violations, "Worker commands must not suppress read failures:\n" + "\n".join(violations)
