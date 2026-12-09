"""Call-graph inventory for Sage's operation engine (`enqueues`, `effects`, `writers`).

Deterministic invariants (locks, Fact callbacks, queue readers, lanes, task catalog, sync route I/O)
are enforced by `app/tests/test_engine_invariants.py`. This script produces the call-graph maps used
during adversarial concurrency reviews.

Usage, from the repository root:
  python3 -I .agents/skills/sage-engine-review/scripts/engine_inventory.py app [section ...]
Sections: enqueues, effects, writers (all when none is named).
"""
import ast
import pathlib
import sys
from collections import defaultdict

PROVIDERS = {"Tailscale", "Cloudflare", "S3", "S3Session"}
PROVIDER_VARIABLES = {"cloudflare": "Cloudflare", "session": "S3Session"}
CLIENT_LIBS = {"httpx", "requests", "boto3", "asyncssh", "acme", "dns", "socket", "subprocess"}
SUBPROCESS_CALLS = {"create_subprocess_exec", "create_subprocess_shell"}
OFFLOADS = {"run_in_executor_with_context": 0, "submit_with_context": 1}
ENQUEUES = ("add_task", "add_tasks", "add_restore", "request_restore")
RESTORES = ("add_restore", "request_restore")
BUILT = ("task", "key")
SECTIONS = ("enqueues", "effects", "writers")
MUTATORS = {"pop", "popitem", "update", "clear", "setdefault", "append", "extend", "insert", "add", "discard", "remove"}


def segment(source, node, width=110):
  text = " ".join((ast.get_source_segment(source, node) or "").split())
  return text if len(text) <= width else text[:width - 1] + "…"


class Module:
  def __init__(self, root, path):
    self.path = path.relative_to(root).as_posix()
    self.name = self.path[:-3]
    self.source = path.read_text()
    self.tree = ast.parse(self.source)
    self.manager = self.name.startswith("services/manager/")
    self.provider = any(isinstance(node, ast.ClassDef) and node.name in PROVIDERS for node in self.tree.body)
    self.imports = {}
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


class Function:
  def __init__(self, module, node, owner=None, parent=None):
    self.module, self.node, self.owner, self.parent = module, node, owner, parent
    self.name = f"{parent.name}.<{node.name}>" if parent else f"{owner}.{node.name}" if owner else node.name
    self.parameters = [arg.arg for arg in node.args.args]
    self.calls = []      # (kind, name, class, call node, argument node or None)
    self.remote = []     # (provider, method, line, summary)
    self.enqueues = []   # (line, keywords, spread, restore entry)
    self.batch_calls = set()  # ids of call nodes nested inside an `add_tasks(...)` call
    self.writes = {}     # service memory written: attribute -> "=" replaced whole or "[]" changed by item
    self.has_tx = False  # opens a DB transaction (`atomic(` or `write()`)

  @property
  def where(self):
    return f"{self.module.path}:{self.node.lineno}"


def own_nodes(function):
  """The nodes of the function's body, without those of nested functions."""
  nested = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
  stack = [node for node in function.node.body if not isinstance(node, nested)]
  while stack:
    node = stack.pop()
    yield node
    stack.extend(child for child in ast.iter_child_nodes(node) if not isinstance(child, nested))


def classes_of(value, assigned, classes):
  found, options = set(), [value]
  while options:
    option = options.pop()
    if isinstance(option, ast.IfExp):
      options += [option.body, option.orelse]
    elif isinstance(option, ast.Call) and isinstance(option.func, ast.Name) and option.func.id in classes:
      found.add(option.func.id)
    elif isinstance(option, ast.Call) and isinstance(option.func, ast.Attribute) and option.func.attr == "session":
      found.add("S3Session")
    elif isinstance(option, ast.Name):
      if option.id in assigned:
        found |= assigned[option.id]
      elif option.id in PROVIDER_VARIABLES:
        found.add(PROVIDER_VARIABLES[option.id])
  return found


def provider_of(value, assigned):
  providers = classes_of(value, assigned, PROVIDERS) & PROVIDERS
  return next(iter(sorted(providers)), None)


def _root_name(expr):
  while isinstance(expr, (ast.Attribute, ast.Call, ast.Subscript)):
    expr = expr.func if isinstance(expr, ast.Call) else expr.value
  return expr.id if isinstance(expr, ast.Name) else None


def _dotted(expr):
  parts = []
  while isinstance(expr, ast.Attribute):
    parts.append(expr.attr)
    expr = expr.value
  if isinstance(expr, ast.Name):
    parts.append(expr.id)
  return list(reversed(parts))


def provider_io_methods(modules, functions):
  """Provider `(class, method)` pairs that perform external I/O (async or synchronous)."""
  client_names = {}
  for module in modules:
    if not module.provider:
      continue
    names = {
        (alias.asname or alias.name).split(".")[0]
        for node in ast.walk(module.tree) if isinstance(node, ast.Import)
        for alias in node.names if alias.name.split(".")[0] in CLIENT_LIBS
    }
    names |= {
        alias.asname or alias.name
        for node in ast.walk(module.tree) if isinstance(node, ast.ImportFrom)
        if node.module and node.module.split(".")[0] in CLIENT_LIBS
        for alias in node.names if alias.name != "*"
    }
    for node in module.tree.body:
      if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and _root_name(node.value) in names:
        names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
    client_names[module.path] = names

  held_clients = defaultdict(set)
  for fn in functions:
    if not (fn.module.provider and fn.owner in PROVIDERS):
      continue
    for node in own_nodes(fn):
      if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and _root_name(node.value) in client_names[fn.module.path]:
        for target in node.targets:
          parts = _dotted(target)
          if len(parts) == 2 and parts[0] == "self":
            held_clients[(fn.module.path, fn.owner)].add(parts[1])

  methods = set()
  for fn in functions:
    if not (fn.module.provider and fn.owner in PROVIDERS):
      continue
    top = fn
    while top.parent is not None:
      top = top.parent
    if top.node.name == "__init__":
      continue
    if isinstance(top.node, ast.AsyncFunctionDef):
      methods.add((top.owner, top.node.name))
      continue
    mod_clients = client_names[fn.module.path]
    cls_clients = held_clients[(fn.module.path, fn.owner)]
    for node in own_nodes(fn):
      if not isinstance(node, ast.Call):
        continue
      parts = _dotted(node.func)
      if _root_name(node.func) in mod_clients or (parts and parts[-1] in SUBPROCESS_CALLS):
        methods.add((top.owner, top.node.name))
        break
      if len(parts) >= 3 and parts[0] == "self" and parts[1] in cls_clients:
        methods.add((top.owner, top.node.name))
        break

  while True:
    more = set()
    for fn in functions:
      if not (fn.module.provider and fn.owner in PROVIDERS):
        continue
      top = fn
      while top.parent is not None:
        top = top.parent
      key = (top.owner, top.node.name)
      if top.node.name == "__init__" or key in methods:
        continue
      for node in own_nodes(fn):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "self"
                and (fn.owner, node.func.attr) in methods):
          more.add(key)
    if not more:
      break
    methods |= more
  return methods


def scan(function, classes, io_methods, services, local_modules):
  source, nodes = function.module.source, list(own_nodes(function))
  assigned = defaultdict(set)
  for node in nodes:
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
      assigned[node.targets[0].id] |= classes_of(node.value, {}, classes)
    elif isinstance(node, (ast.For, ast.AsyncFor)) and isinstance(node.iter, (ast.Tuple, ast.List)):
      if isinstance(node.target, ast.Name):
        for item in node.iter.elts:
          assigned[node.target.id] |= classes_of(item, {}, classes)
      elif isinstance(node.target, ast.Tuple):
        for item in node.iter.elts:
          if isinstance(item, (ast.Tuple, ast.List)) and len(item.elts) == len(node.target.elts):
            for target, element in zip(node.target.elts, item.elts):
              if isinstance(target, ast.Name):
                assigned[target.id] |= classes_of(element, {}, classes)
  assigned = {name: found for name, found in assigned.items() if found}

  bound = defaultdict(list)
  for node in nodes:
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
      options = [node.value]
      while options:
        option = options.pop()
        if isinstance(option, ast.IfExp):
          options += [option.body, option.orelse]
        elif isinstance(option, ast.Attribute):
          bound[node.targets[0].id].append(option)

  awaited = {id(node.value) for node in nodes if isinstance(node, ast.Await)}

  if function.owner in services and function.node.name != "__init__":
    for node in nodes:
      targets = node.targets if isinstance(node, (ast.Assign, ast.Delete)) else [node.target] if isinstance(
          node, (ast.AugAssign, ast.AnnAssign)) else []
      if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in MUTATORS:
        targets = [ast.Subscript(value=node.func.value, slice=ast.Constant(None), ctx=ast.Load())]
      while targets:
        target = targets.pop()
        if isinstance(target, ast.Tuple):
          targets += target.elts
        held = target
        while isinstance(held, ast.Subscript):
          held = held.value
        whole = held is target
        if (isinstance(held, ast.Attribute) and isinstance(held.value, ast.Name) and held.value.id == "self"
                and held.attr != "lock"):
          function.writes[held.attr] = "=" if whole or function.writes.get(held.attr) == "=" else "[]"

  for node in nodes:
    if isinstance(node, ast.Call):
      func = node.func
      name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
      if name == "add_tasks":
        for child in ast.walk(node):
          if isinstance(child, ast.Call) and child is not node:
            function.batch_calls.add(id(child))
      references = [(func, None)]
      if name in OFFLOADS and len(node.args) > OFFLOADS[name]:
        references.append((node.args[OFFLOADS[name]], node.args[OFFLOADS[name]]))
      for reference, argument in references:
        if isinstance(reference, ast.Attribute):
          value = reference.value
          if isinstance(value, ast.Name) and value.id == "self":
            function.calls.append(("self", reference.attr, function.owner, node, argument))
          elif isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id in classes:
            function.calls.append(("class", reference.attr, value.func.id, node, argument))
          elif isinstance(value, ast.Name) and classes_of(value, assigned, classes):
            for owner in sorted(classes_of(value, assigned, classes)):
              function.calls.append(("class", reference.attr, owner, node, argument))
          elif isinstance(value, ast.Name) and function.module.imports.get(value.id) in local_modules:
            function.calls.append(
                ("module", reference.attr, local_modules[function.module.imports[value.id]], node, argument))
          provider = provider_of(value, assigned)
          if provider and not function.module.provider and (
                  argument is not None or id(node) in awaited or (provider, reference.attr) in io_methods):
            arguments = node.args[OFFLOADS[name] + 1:] if argument is not None else node.args
            summary = ", ".join(segment(source, item, 70) for item in arguments[:2])
            function.remote.append((provider, reference.attr, node.lineno, summary))
        elif isinstance(reference, ast.Name) and reference.id in bound:
          for option in bound[reference.id]:
            if isinstance(option.value, ast.Name) and option.value.id == "self":
              function.calls.append(("self", option.attr, function.owner, node, argument))
            elif isinstance(option.value, ast.Call) and isinstance(option.value.func, ast.Name) and option.value.func.id in classes:
              function.calls.append(("class", option.attr, option.value.func.id, node, argument))
            elif isinstance(option.value, ast.Name) and classes_of(option.value, assigned, classes):
              for owner in sorted(classes_of(option.value, assigned, classes)):
                function.calls.append(("class", option.attr, owner, node, argument))
        elif isinstance(reference, ast.Name):
          function.calls.append(("function", reference.id, None, node, argument))
      named = {keyword.arg: keyword.value for keyword in node.keywords if keyword.arg is not None}
      if name in ENQUEUES and named:
        function.enqueues.append((node.lineno, named, [keyword.value for keyword in node.keywords if keyword.arg is None],
                                  name in RESTORES))
    elif (isinstance(node, ast.Return) and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name)
          and node.value.func.id == "dict" and all(any(keyword.arg == built for keyword in node.value.keywords) for built in BUILT)):
      function.enqueues.append((node.lineno, {keyword.arg: keyword.value for keyword in node.value.keywords if keyword.arg},
                                [keyword.value for keyword in node.value.keywords if keyword.arg is None], False))
    elif isinstance(node, ast.With):
      for item in node.items:
        if segment(source, item.context_expr) == "write()":
          function.has_tx = True


def collect(root):
  modules = [Module(root, path) for path in sorted(root.rglob("*.py"))
             if not any(part in ("tests", "site-packages") or part.startswith(".") for part in path.relative_to(root).parts)]
  classes = {node.name for module in modules for node in module.tree.body if isinstance(node, ast.ClassDef)}
  services = {node.name for module in modules for node in module.tree.body if isinstance(node, ast.ClassDef)
              and any(isinstance(base, ast.Name) and base.id == "Base" for base in node.bases)}
  functions = []

  def visit(module, body, owner=None, parent=None):
    for node in body:
      if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        function = Function(module, node, owner, parent)
        functions.append(function)
        visit(module, node.body, owner, function)
      elif isinstance(node, ast.ClassDef) and parent is None:
        visit(module, node.body, node.name)

  local_modules = {}
  for module in modules:
    local_modules[module.name] = module.name
    if module.name.endswith("/__init__"):
      local_modules[module.name[:-9]] = module.name
  for module in modules:
    visit(module, module.tree.body)
  io_methods = provider_io_methods(modules, functions)
  for function in functions:
    scan(function, classes, io_methods, services, local_modules)
  return functions


def resolver(functions):
  by_method, by_function, by_module_function, manager_methods, nested = (
      defaultdict(list), defaultdict(list), defaultdict(list), defaultdict(list), {})
  for function in functions:
    if function.parent is not None:
      nested[(function.parent, function.node.name)] = function
    elif function.owner:
      by_method[(function.owner, function.node.name)].append(function)
      if function.module.manager:
        manager_methods[function.node.name].append(function)
    else:
      by_function[function.node.name].append(function)
      by_module_function[(function.module.name, function.node.name)].append(function)

  def resolve(caller, kind, name, owner):
    if kind == "self":
      return manager_methods.get(name, []) if caller.module.manager else by_method.get((owner, name), [])
    if kind == "class":
      return manager_methods.get(name, []) if owner == "Manager" else by_method.get((owner, name), [])
    if kind == "module":
      return by_module_function.get((owner, name), [])
    scope = caller
    while scope is not None:
      if (scope, name) in nested:
        return [nested[(scope, name)]]
      scope = scope.parent
    return by_function.get(name, [])
  return resolve


def explain(function, expr, call=None, caller=None, depth=2):
  notes = []
  for name in sorted({node.id for node in ast.walk(expr) if isinstance(node, ast.Name)}):
    found = []
    if call is not None and name in function.parameters:
      position = function.parameters.index(name) - (1 if function.owner else 0)
      given = next((keyword.value for keyword in call.keywords if keyword.arg == name), None)
      if given is None and 0 <= position < len(call.args):
        given = call.args[position]
      if given is not None:
        found.append((given, caller))
    for node in own_nodes(function):
      if isinstance(node, ast.Assign) and any(
              (isinstance(target, ast.Name) and target.id == name)
              or (isinstance(target, ast.Tuple) and any(isinstance(item, ast.Name) and item.id == name for item in target.elts))
              for target in node.targets):
        found.append((node.value, function))
      elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("add", "update")
            and isinstance(node.func.value, ast.Name) and node.func.value.id == name and node.args):
        found.append((node.args[0], function))
    for value, owner in found:
      held = segment(owner.module.source, value, 90)
      if held == name:
        continue
      notes.append(f"{name}={held}")
      if depth > 1 and owner is function:
        inner = explain(function, value, call, caller, depth - 1)
        if inner:
          notes.append(inner)
  return "; ".join(dict.fromkeys(notes))


def task_bodies(resolve, function, value, seen=frozenset()):
  if isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name) and value.value.id == "self":
    return resolve(function, "self", value.attr, function.owner)
  if isinstance(value, ast.Attribute) and isinstance(value.value, ast.Call) and isinstance(value.value.func, ast.Name):
    return resolve(function, "class", value.attr, value.value.func.id)
  if isinstance(value, ast.IfExp):
    return task_bodies(resolve, function, value.body, seen) + task_bodies(resolve, function, value.orelse, seen)
  if isinstance(value, ast.Name) and value.id not in seen:
    held = []
    for node in own_nodes(function):
      for target in node.targets if isinstance(node, ast.Assign) else ():
        if isinstance(target, ast.Name) and target.id == value.id:
          held.append(node.value)
        elif isinstance(target, ast.Tuple):
          position = next((index for index, item in enumerate(target.elts)
                           if isinstance(item, ast.Name) and item.id == value.id), None)
          options = [node.value] if position is not None else []
          while options:
            option = options.pop()
            if isinstance(option, ast.IfExp):
              options += [option.body, option.orelse]
            elif isinstance(option, ast.Tuple) and len(option.elts) == len(target.elts):
              held.append(option.elts[position])
    if held:
      return [body for assigned in held for body in task_bodies(resolve, function, assigned, seen | {value.id})]
  if isinstance(value, ast.Name):
    return resolve(function, "function", value.id, None)
  if isinstance(value, ast.Call):
    return [body for argument in value.args for body in task_bodies(resolve, function, argument, seen)]
  return []


def main():
  root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "app")
  wanted = set(sys.argv[2:]) or set(SECTIONS)
  functions = collect(root)
  resolve = resolver(functions)
  callers = defaultdict(set)
  for function in functions:
    for kind, name, owner, _, _ in function.calls:
      for callee in resolve(function, kind, name, owner):
        if callee is not function:
          callers[callee].add(function)

  commands = {function for function in functions if function.parent is None and function.owner is None
              and function.has_tx and not any(segment(function.module.source, d) == "contextmanager"
                                              for d in function.node.decorator_list)}

  def row_writes(*functions_):
    return sorted({callee.node.name for function in functions_ for kind, name, owner, _, _ in function.calls
                   if kind in ("function", "module") for callee in resolve(function, kind, name, owner)
                   if callee in commands})

  def text(function, keywords, key, default="", width=160):
    return segment(function.module.source, keywords[key], width) if key in keywords else default

  tasks, rows, wrappers, admission_rows = defaultdict(list), [], {}, []
  for function in functions:
    for line, keywords, spread, restore in function.enqueues:
      site = f"{function.module.path}:{line}"
      scopes, policy = text(function, keywords, "scopes", "—"), text(function, keywords, "on_conflict", "DEDUP")
      if restore:
        scopes, policy = "none (runs alone)", "RESTORE (outside admission)"
      task = keywords.get("task")
      if not (isinstance(task, ast.Name) and task.id in function.parameters):
        held = " ".join(filter(None, (explain(function, keywords[key]) for key in ("scopes", "on_conflict") if key in keywords)))
        scopes = f"{scopes} [{held}]" if held else scopes
      writes = row_writes(function)
      extras = []
      for field in ("refused_by", "cancels"):
        if field in keywords:
          extras.append(f"{field}={text(function, keywords, field)}")
      if spread:
        spread_text = ", ".join("**" + segment(function.module.source, value, 80) for value in spread)
        spread_held = "; ".join(filter(None, (explain(function, value) for value in spread)))
        extras.append(f"spread={spread_text}" + (f" [{spread_held}]" if spread_held else ""))
      if writes:
        extras.append(f"writes={', '.join(writes)}")
      rows.append(f"{site}  {function.name}  key={text(function, keywords, 'key', '—')}"
                  f"{'  name=' + text(function, keywords, 'name') if 'name' in keywords else ''}  scopes={scopes}"
                  f"  {policy.replace('OnConflict.', '')}  lane={text(function, keywords, 'executor')}"
                  f"  quiet={text(function, keywords, 'quiet', 'False')}  task={text(function, keywords, 'task')}"
                  f"  params={text(function, keywords, 'params', '—')}  inputs={text(function, keywords, 'inputs', '—')}"
                  f"{('  ' + '  '.join(extras)) if extras else ''}")
      if any(k in keywords for k in ("refused_by", "cancels")) or spread:
        admission_rows.append(f"{site}  {function.name}  {'  '.join(extras)}")
      if isinstance(task, ast.Name) and task.id in function.parameters:
        wrappers[function] = (task.id, keywords, spread, site)
      for body in task_bodies(resolve, function, task):
        tasks[body].append((site, scopes, policy))

  for function in functions:
    for kind, name, owner, node, argument in function.calls:
      if argument is not None:
        continue
      for wrapper in resolve(function, kind, name, owner):
        if wrapper not in wrappers:
          continue
        parameter, keywords, spread, site = wrappers[wrapper]
        position = wrapper.parameters.index(parameter) - (1 if wrapper.owner else 0)
        given = next((keyword.value for keyword in node.keywords if keyword.arg == parameter), None)
        given = given if given is not None else node.args[position] if len(node.args) > position else None
        scopes = text(wrapper, keywords, "scopes", "—")
        held = explain(wrapper, keywords["scopes"], node, function) if "scopes" in keywords else ""
        scopes = f"{scopes} [{held}]" if held else scopes
        policy = text(wrapper, keywords, "on_conflict", "DEDUP")
        rule = explain(wrapper, keywords["on_conflict"], node, function) if "on_conflict" in keywords else ""
        policy = f"{policy} [{rule}]" if rule else policy
        writes = row_writes(function, wrapper)
        batch = "  batch=add_tasks" if id(node) in function.batch_calls else ""
        spread_note = ""
        if spread:
          spread_held = "; ".join(filter(None, (explain(wrapper, value, node, function) for value in spread)))
          spread_note = f"  admission=[{spread_held}]" if spread_held else ""
        for body in task_bodies(resolve, function, given):
          tasks[body].append((f"{function.module.path}:{node.lineno} via {wrapper.name}", scopes, policy))
          rows.append(f"{function.module.path}:{node.lineno}  {function.name}  via {wrapper.name}  task={body.name}"
                      f"  scopes={scopes}  {policy}{batch}{spread_note}"
                      f"{'  writes=' + ', '.join(writes) if writes else ''}"
                      f"  call={segment(function.module.source, node, 220)}")

  def reaching(function, depth=12):
    """Task bodies reaching `function` (continuing past inline-called task bodies), plus non-task roots."""
    seen, frontier, found, roots = {function}, [function], {}, set()
    for _ in range(depth):
      following = []
      for current in frontier:
        if current in tasks:
          found[current] = tasks[current]
        above = callers.get(current, ())
        if not above and current.parent is not None:
          above = {current.parent}
        if not above and current not in tasks:
          roots.add(f"route {current.name}" if current.module.name.startswith("routes/")
                    else f"{current.name}, which is passed as a value" if current.parent is not None else current.name)
        for caller in above:
          if caller not in seen:
            seen.add(caller)
            following.append(caller)
      frontier = following
    return found, roots

  if "enqueues" in wanted:
    print(f"## enqueues ({len(rows)}): site, request function, key, name, scopes, policy, lane, quiet, task")
    print("\n".join(sorted(rows)), end="\n\n")
    print(f"### admission precedence / cancels ({len(admission_rows)})")
    print("\n".join(sorted(admission_rows)), end="\n\n")

  if "effects" in wanted:
    remote = [function for function in functions if function.remote]
    print(f"## effects ({sum(len(function.remote) for function in remote)} remote calls in {len(remote)} functions):"
          " each with all task bodies reaching it (including inline calls through task bodies)")
    for function in sorted(remote, key=lambda f: f.where):
      found, roots = reaching(function)
      print(f"{function.where}  {function.name}")
      for provider, method, line, summary in sorted(function.remote, key=lambda item: item[2]):
        print(f"    {line}  {provider}.{method}({summary})")
      for body, sites in sorted(found.items(), key=lambda item: item[0].name):
        for site, scopes, policy in sites:
          print(f"    ← task {body.name}  scopes={scopes}  {policy.replace('OnConflict.', '')}  ({site})")
      for name in sorted(roots):
        print(f"    ← no task: reached from {name}")
    print()

  if "writers" in wanted:
    writers = sorted((function for function in functions if function.writes), key=lambda f: f.where)
    print(f"## writers ({len(writers)}): service memory writes (= replaced whole, [] changed by item; async: may follow await)")
    for function in writers:
      found, roots = reaching(function)
      written = ", ".join(f"{attribute}{kind}" for attribute, kind in sorted(function.writes.items()))
      print(f"{function.where}  {function.name}{'  async' if isinstance(function.node, ast.AsyncFunctionDef) else ''}"
            f"  {written}")
      for body, sites in sorted(found.items(), key=lambda item: item[0].name):
        for site, scopes, policy in sites:
          print(f"    ← task {body.name}  scopes={scopes}  {policy.replace('OnConflict.', '')}  ({site})")
      for name in sorted(roots):
        print(f"    ← no task: reached from {name}")
    print()


if __name__ == "__main__":
  main()
