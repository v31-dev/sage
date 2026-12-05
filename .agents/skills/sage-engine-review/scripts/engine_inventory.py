"""The engine's inventory, read from Sage's source: what the sage-engine-review skill checks.

Usage, from the repository root:
  python3 -I .agents/skills/sage-engine-review/scripts/engine_inventory.py app [section ...]
Sections: enqueues, effects, writers, locks, readers, facts, decisions (all when none is named).

Calls are resolved by name: `self.<method>` inside the Manager's mixins (any mixin's method), `<Class>().<method>`, a
method on a local variable holding a class instance (including a loop over instances) or a provider variable, plain
functions, functions on imported local modules, a local bound to methods (each branch of a conditional), and a function
handed to an offload helper. A list of the tasks that reach a line can therefore name more than really do: read the
source behind a line before citing it, and complete what a name cannot show (a scope held in a variable, a writer
reached through a value passed in).
"""
import ast
import pathlib
import sys
from collections import defaultdict

# The service classes that reach outside the manager (SSH to workers, Cloudflare, S3). A call on one, or on a variable
# that holds one, is remote when it is awaited, offloaded or one of the class's async methods; any other call on one
# reads what it holds in memory. Variables named here hold one by convention.
PROVIDERS = {"Tailscale", "Cloudflare", "S3", "S3Session"}
PROVIDER_VARIABLES = {"cloudflare": "Cloudflare", "session": "S3Session"}
# The offload helpers, with the position of the function they run.
OFFLOADS = {"run_in_executor_with_context": 0, "submit_with_context": 1}
ENQUEUES = ("add_task", "add_restore", "request_restore")
# A function that returns `dict(task=..., key=..., ...)` builds an `add_task`'s arguments for its callers to spread
# into one, so that `dict` is an enqueue too, and the function a wrapper when its task is a parameter.
BUILT = ("task", "key")
QUEUE_READS = {"task_snapshot", "has_task", "cancel_tasks", "is_busy"}
# The last name of a call that requests work, checks a Fact or publishes (besides any `request_*`).
SIGNALS = {"add_task", "add_restore", "check", "changed", "publish", "notify"}
SECTIONS = ("enqueues", "effects", "writers", "locks", "readers", "facts", "decisions")
# The calls that change a collection in place: a write of the service memory that holds it.
MUTATORS = {"pop", "popitem", "update", "clear", "setdefault", "append", "extend", "insert", "add", "discard", "remove"}
# The libraries whose calls leave the manager (HTTP, SSH, S3, DNS, a child process).
CLIENTS = {"httpx", "requests", "boto3", "asyncssh", "acme", "dns", "socket", "subprocess"}
SUBPROCESSES = {"create_subprocess_exec", "create_subprocess_shell"}


def segment(source, node, width=110):
  text = " ".join((ast.get_source_segment(source, node) or "").split())
  return text if len(text) <= width else text[:width - 1] + "…"


def signals(name):
  last = name.rsplit(".", 1)[-1]
  return last in SIGNALS or last.startswith("request_")


def marked(names):
  return ", ".join(f"*{name}" if signals(name) else name for name in names) or "—"


class Module:
  def __init__(self, root, path):
    self.path = path.relative_to(root).as_posix()
    self.name = self.path[:-3]
    self.source = path.read_text()
    self.tree = ast.parse(self.source)
    self.manager = self.name.startswith("services/manager/")
    # A service module's own records: the fields of the dataclasses a module defining a service class declares.
    classes = [node for node in self.tree.body if isinstance(node, ast.ClassDef)]
    self.owns_service = any(isinstance(base, ast.Name) and base.id == "Base" for node in classes for base in node.bases)
    self.record_fields = {item.target.id for node in classes
                          if any("dataclass" in ast.unparse(decorator) for decorator in node.decorator_list)
                          for item in node.body if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name)}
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
          if alias.name == "*":
            continue
          local = alias.asname or alias.name
          self.imports[local] = "/".join([*base, alias.name])


class Function:
  def __init__(self, module, node, owner=None, parent=None):
    self.module, self.node, self.owner, self.parent = module, node, owner, parent
    self.name = f"{parent.name}.<{node.name}>" if parent else f"{owner}.{node.name}" if owner else node.name
    self.parameters = [arg.arg for arg in node.args.args]
    self.calls = []           # (kind, name, class, call node, argument node or None)
    self.remote = []          # (provider, method, line, summary)
    self.enqueues = []        # (line, keywords, spread): the named arguments, and those spread from another value
    self.locks = []           # (line, lock or transaction, names called)
    self.async_locks = set()  # the lines of the locks entered with `async with`: asyncio locks, which never block the loop
    self.entered = []         # (line, function name, text, names called): a `with` on a plain function's call
    self.writes = {}          # service memory written: attribute → "=" replaced whole or "[]" changed by item
    self.queue_reads, self.params_read = set(), set()
    self.fact_checks, self.facts, self.comparisons = [], [], []
    self.compared, self.read_off = set(), []  # owner methods compared; (line, attribute, text) compared off a value
    self.returned = []        # (line, text): a comparison of a value an owner's call returned, through local names

  @property
  def where(self):
    return f"{self.module.path}:{self.node.lineno}"


def own_nodes(function):
  """The nodes of the function's body, without those of the functions nested in it."""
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


def scan(function, classes, async_methods, services, local_modules):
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
  # A local bound to methods, `body = self.a if ... else self.b`, and called: a call of each.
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
                  argument is not None or id(node) in awaited or (provider, reference.attr) in async_methods):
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
        function.enqueues.append((node.lineno, named, [keyword.value for keyword in node.keywords if keyword.arg is None]))
      if name in QUEUE_READS:
        function.queue_reads.add(name)
      if name == "check" and isinstance(func, ast.Attribute) and not node.args and not node.keywords:
        function.fact_checks.append((node.lineno, segment(source, func.value, 50)))
      if name == "Fact":
        function.facts.append((node.lineno, node))
    elif (isinstance(node, ast.Return) and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name)
          and node.value.func.id == "dict" and all(any(keyword.arg == built for keyword in node.value.keywords) for built in BUILT)):
      function.enqueues.append((node.lineno, {keyword.arg: keyword.value for keyword in node.value.keywords if keyword.arg},
                                [keyword.value for keyword in node.value.keywords if keyword.arg is None]))
    elif isinstance(node, ast.Subscript) and isinstance(node.value, ast.Subscript):
      inner = node.value
      if isinstance(inner.slice, ast.Constant) and inner.slice.value == "params" and isinstance(node.slice, ast.Constant):
        function.params_read.add(node.slice.value)
    elif isinstance(node, (ast.With, ast.AsyncWith)):
      called = sorted({segment(source, call.func, 60) for statement in node.body for call in ast.walk(statement)
                       if isinstance(call, ast.Call)})
      expressions = [segment(source, item.context_expr) for item in node.items]
      if any("lock" in text.lower() or "atomic(" in text for text in expressions):
        function.locks.append((node.lineno, segment(source, node.items[0].context_expr, 40), called))
        if isinstance(node, ast.AsyncWith):
          function.async_locks.add(node.lineno)
      for item in node.items:
        if isinstance(item.context_expr, ast.Call) and isinstance(item.context_expr.func, ast.Name):
          function.entered.append((node.lineno, item.context_expr.func.id, segment(source, item.context_expr, 40), called))
    elif isinstance(node, ast.Compare) and function.module.name.startswith(("services/manager/", "routes/")):
      sides = [node.left, *node.comparators]
      owner_fact = any(isinstance(side, ast.Call) and isinstance(side.func, ast.Attribute)
                       and isinstance(side.func.value, ast.Call) and isinstance(side.func.value.func, ast.Name)
                       and side.func.value.func.id in classes for side in sides)
      literal = any(isinstance(side, ast.Constant) and isinstance(side.value, str) for side in sides)
      if owner_fact and literal:
        function.comparisons.append((node.lineno, segment(source, node, 90)))
        function.compared.update(side.func.attr for side in sides if isinstance(side, ast.Call)
                                 and isinstance(side.func, ast.Attribute))
      elif literal:
        function.read_off.extend((node.lineno, side.attr, segment(source, node, 90)) for side in sides
                                 if isinstance(side, ast.Attribute))


def returned_values(function, services, source, nodes):
  """The comparisons, in a workflow or a route, of a value a memory owner's call returned (a service that is not a
  provider): the call itself, or a local
  assigned from it or from another such local, at any depth of attributes. A check against None (whether it is known)
  is left out."""
  owners = services - set(PROVIDERS)

  def from_owner(expression):
    """The owner's call itself, read whole or by attribute or item, not a value another call made of it."""
    while isinstance(expression, (ast.Attribute, ast.Subscript)):
      expression = expression.value
    return (isinstance(expression, ast.Call) and isinstance(expression.func, ast.Attribute)
            and isinstance(expression.func.value, ast.Call) and isinstance(expression.func.value.func, ast.Name)
            and expression.func.value.func.id in owners)

  def uses(expression, names):
    """An expression of the names with no call in it: an attribute, an item, a choice between them."""
    nodes_ = list(ast.walk(expression))
    return not any(isinstance(node, ast.Call) for node in nodes_) and any(
        isinstance(node, ast.Name) and node.id in names for node in nodes_)

  tainted, grown = set(), True
  while grown:
    grown = False
    for node in nodes:
      if isinstance(node, (ast.Assign, ast.For, ast.AsyncFor)):
        value = node.value if isinstance(node, ast.Assign) else node.iter
        if from_owner(value) or uses(value, tainted):
          targets = node.targets if isinstance(node, ast.Assign) else [node.target]
          for name in {n.id for target in targets for n in ast.walk(target) if isinstance(n, ast.Name)} - tainted:
            tainted.add(name)
            grown = True
  for node in nodes:
    if not isinstance(node, ast.Compare):
      continue
    sides = [node.left, *node.comparators]
    if all(isinstance(op, (ast.Is, ast.IsNot)) for op in node.ops) and any(
            isinstance(side, ast.Constant) and side.value is None for side in sides):
      continue
    if any(uses(side, tainted) or from_owner(side) for side in sides):
      function.returned.append((node.lineno, segment(source, node, 90)))


def collect(root):
  modules = [Module(root, path) for path in sorted(root.rglob("*.py"))
             if not any(part in ("tests", "site-packages") or part.startswith(".") for part in path.relative_to(root).parts)]
  classes = {node.name for module in modules for node in module.tree.body if isinstance(node, ast.ClassDef)}
  services = {node.name for module in modules for node in module.tree.body if isinstance(node, ast.ClassDef)
              and any(isinstance(base, ast.Name) and base.id == "Base" for base in node.bases)}
  async_methods = {(node.name, item.name) for module in modules if module.provider for node in module.tree.body
                   if isinstance(node, ast.ClassDef) and node.name in PROVIDERS
                   for item in node.body if isinstance(item, ast.AsyncFunctionDef)}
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
  for function in functions:
    scan(function, classes, async_methods, services, local_modules)
    if function.module.name.startswith(("services/manager/", "routes/")):
      returned_values(function, services, function.module.source, list(own_nodes(function)))
  # A `with` on a context manager that opens a transaction holds that transaction, as `with db.atomic()` does.
  transactions = {function.node.name for function in functions if function.parent is None and function.owner is None
                  and any(lock for _, lock, _ in function.locks if "atomic(" in lock)
                  and any(segment(function.module.source, decorator) == "contextmanager"
                          for decorator in function.node.decorator_list)}
  for function in functions:
    function.locks.extend((line, text, called) for line, name, text, called in function.entered if name in transactions)
  calling_out(modules, functions)
  return functions


def chain(func):
  """A called expression's dotted names from its base, `self.http.request` → ['self', 'http', 'request']."""
  names = []
  while isinstance(func, ast.Attribute):
    names.append(func.attr)
    func = func.value
  return [func.id, *reversed(names)] if isinstance(func, ast.Name) else list(reversed(names))


def calling_out(modules, functions):
  """Marks each lock block of a class that is held across a call out of the manager: a client library's call (on its
  module, a module-level client, or a client the class keeps on `self`), made in the block or by a method it calls on
  `self` or on `<Class>()`."""
  def client_call(value, names):
    return isinstance(value, ast.Call) and bool(chain(value.func)) and chain(value.func)[0] in names

  out, held = {}, defaultdict(set)
  for module in modules:
    names = {(alias.asname or alias.name).split(".")[0] for node in ast.walk(module.tree) if isinstance(node, ast.Import)
             for alias in node.names if alias.name.split(".")[0] in CLIENTS}
    names |= {target.id for node in module.tree.body if isinstance(node, ast.Assign) and client_call(node.value, names)
              for target in node.targets if isinstance(target, ast.Name)}
    out[module.path] = names
  for function in functions:
    if function.owner:
      held[(function.module.path, function.owner)] |= {
          target.attr for node in own_nodes(function) if isinstance(node, ast.Assign) and client_call(node.value, out[function.module.path])
          for target in node.targets if isinstance(target, ast.Attribute) and chain(target)[:1] == ["self"]}

  def outward(function, names):
    path = chain(names) if isinstance(names, ast.AST) else names
    return bool(path) and (path[0] in out[function.module.path] or path[-1] in SUBPROCESSES
                           or (path[0] == "self" and len(path) > 2
                               and path[1] in held[(function.module.path, function.owner)]))

  def top(function):
    while function.parent is not None:
      function = function.parent
    return function

  reaching = {(top(function).module.path, top(function).owner, top(function).node.name) for function in functions
              if function.owner and any(outward(function, node.func) for node in own_nodes(function) if isinstance(node, ast.Call))}
  while True:
    more = {(top(function).module.path, top(function).owner, top(function).node.name) for function in functions
            if function.owner and any(kind == "self" and (function.module.path, function.owner, name) in reaching
                                      for kind, name, _, _, _ in function.calls)} - reaching
    if not more:
      break
    reaching |= more
  methods = {(owner, name) for _, owner, name in reaching}
  for function in functions:
    if not function.owner:
      continue
    for index, (line, lock, called) in enumerate(function.locks):
      across = [name for name in called if outward(function, name.split("."))
                or (name.startswith("self.") and name.count(".") == 1
                    and (function.module.path, function.owner, name[5:]) in reaching)
                or (name.count("().") == 1 and name.count(".") == 1 and tuple(name.split("().")) in methods)]
      if across:
        function.locks[index] = (line, lock, called, across)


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
  """What the names in an enqueue's expression hold: a wrapper's argument from its call, the function's own assignment
  and what is added to it."""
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


def held_values(function, expr, call=None, caller=None, depth=2):
  """The expression with what its names hold, as `explain` finds them, as nodes."""
  found = [expr]
  for name in sorted({node.id for node in ast.walk(expr) if isinstance(node, ast.Name)}):
    if call is not None and name in function.parameters:
      position = function.parameters.index(name) - (1 if function.owner else 0)
      given = next((keyword.value for keyword in call.keywords if keyword.arg == name), None)
      if given is None and 0 <= position < len(call.args):
        given = call.args[position]
      if given is not None:
        found.append(given)
    for node in own_nodes(function):
      if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == name for target in node.targets):
        found.extend(held_values(function, node.value, call, caller, depth - 1) if depth > 1 else [node.value])
  return found


def builders(values):
  """The functions called in the values: for scopes, the builders they come from."""
  return {chain(node.func)[-1] for value in values for node in ast.walk(value)
          if isinstance(node, ast.Call) and chain(node.func)}


def per_item(values):
  """Whether the values build a scope for each item of a collection: a task of several subjects."""
  return any(isinstance(node, (ast.GeneratorExp, ast.ListComp, ast.SetComp)) for value in values for node in ast.walk(value))


def task_bodies(resolve, function, value, seen=frozenset()):
  if isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name) and value.value.id == "self":
    return resolve(function, "self", value.attr, function.owner)
  if isinstance(value, ast.Attribute) and isinstance(value.value, ast.Call) and isinstance(value.value.func, ast.Name):
    return resolve(function, "class", value.attr, value.value.func.id)
  if isinstance(value, ast.IfExp):
    return task_bodies(resolve, function, value.body, seen) + task_bodies(resolve, function, value.orelse, seen)
  if isinstance(value, ast.Name) and value.id not in seen:
    # A local the function binds, `name, task = (..., self.a) if ... else (..., self.b)`: what each branch gives it.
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
    # A body wrapped by a call, `task=settling(self.backup)`: the bodies it is given.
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

  # The commands that write rows in their own transaction; a request function that calls one writes rows around its
  # `add_task`.
  transactions = {function.node.name for function in functions if function.parent is None and function.owner is None
                  and any(lock for _, lock, *_ in function.locks if "atomic(" in lock)}
  commands = {function for function in functions if function.parent is None and function.owner is None
              and function.node.name not in transactions and any(
                  lock == "write()" or "atomic(" in lock for _, lock, *_ in function.locks)}

  def row_writes(*functions_):
    return sorted({callee.node.name for function in functions_ for kind, name, owner, _, _ in function.calls
                   if kind in ("function", "module") for callee in resolve(function, kind, name, owner)
                   if callee in commands})

  def text(function, keywords, key, default="", width=160):
    return segment(function.module.source, keywords[key], width) if key in keywords else default

  # Each task body with the enqueues that queue it; an enqueue whose task is a parameter is a wrapper, and the
  # argument its callers pass for it is the body.
  tasks, rows, wrappers, entries = defaultdict(list), [], {}, []
  for function in functions:
    for line, keywords, spread in function.enqueues:
      site = f"{function.module.path}:{line}"
      scopes, policy = text(function, keywords, "scopes", "—"), text(function, keywords, "on_conflict", "DEDUP")
      task = keywords.get("task")
      if not (isinstance(task, ast.Name) and task.id in function.parameters):
        held = " ".join(explain(function, keywords[key]) for key in ("scopes", "on_conflict") if key in keywords)
        scopes = f"{scopes} [{held}]" if held else scopes
      writes = row_writes(function)
      rows.append(f"{site}  {function.name}  key={text(function, keywords, 'key', '—')}"
                  f"{'  name=' + text(function, keywords, 'name') if 'name' in keywords else ''}  scopes={scopes}"
                  f"  {policy.replace('OnConflict.', '')}  lane={text(function, keywords, 'executor')}"
                  f"  quiet={text(function, keywords, 'quiet', 'False')}  task={text(function, keywords, 'task')}"
                  f"  params={text(function, keywords, 'params', '—')}  inputs={text(function, keywords, 'inputs', '—')}"
                  f"{'  spread=' + ', '.join('**' + segment(function.module.source, value, 80) for value in spread) if spread else ''}"
                  f"{'  writes=' + ', '.join(writes) if writes else ''}")
      if isinstance(task, ast.Name) and task.id in function.parameters:
        wrappers[function] = (task.id, keywords, site)
      else:
        values = held_values(function, keywords["scopes"]) if "scopes" in keywords else []
        entries.append((site, text(function, keywords, "task"), scopes, builders(values), per_item(values), writes))
      for body in task_bodies(resolve, function, task):
        tasks[body].append((site, scopes, policy))
  for function in functions:
    for kind, name, owner, node, argument in function.calls:
      if argument is not None:
        continue
      for wrapper in resolve(function, kind, name, owner):
        if wrapper not in wrappers:
          continue
        parameter, keywords, site = wrappers[wrapper]
        position = wrapper.parameters.index(parameter) - (1 if wrapper.owner else 0)
        given = next((keyword.value for keyword in node.keywords if keyword.arg == parameter), None)
        given = given if given is not None else node.args[position] if len(node.args) > position else None
        scopes = text(wrapper, keywords, "scopes", "—")
        held = explain(wrapper, keywords["scopes"], node, function) if "scopes" in keywords else ""
        scopes = f"{scopes} [{held}]" if held else scopes
        policy = text(wrapper, keywords, "on_conflict", "DEDUP")
        rule = explain(wrapper, keywords["on_conflict"], node, function) if "on_conflict" in keywords else ""
        policy = f"{policy} [{rule}]" if rule else policy
        values = held_values(wrapper, keywords["scopes"], node, function) if "scopes" in keywords else []
        writes = row_writes(function, wrapper)
        for body in task_bodies(resolve, function, given):
          tasks[body].append((f"{function.module.path}:{node.lineno} via {wrapper.name}", scopes, policy))
          rows.append(f"{function.module.path}:{node.lineno}  {function.name}  via {wrapper.name}  task={body.name}"
                      f"  scopes={scopes}  {policy}{'  writes=' + ', '.join(writes) if writes else ''}"
                      f"  call={segment(function.module.source, node, 220)}")
          entries.append((f"{function.module.path}:{node.lineno} via {wrapper.name}", body.name, scopes, builders(values),
                          per_item(values), writes))

  def reaching(function, depth=12):
    """The task bodies that reach the function, and the roots without a task above them that call it."""
    seen, frontier, found, roots = {function}, [function], {}, set()
    for _ in range(depth):
      following = []
      for current in frontier:
        if current in tasks:
          found[current] = tasks[current]
          continue
        above = callers.get(current, ())
        if not above and current.parent is not None:
          # A closure passed as a value (to a retry, or as a pre-check) runs for the function that defines it.
          above = {current.parent}
        if not above:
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

  if "effects" in wanted:
    remote = [function for function in functions if function.remote]
    print(f"## effects ({sum(len(function.remote) for function in remote)} remote calls in {len(remote)} functions):"
          " each with the tasks that reach it (inline calls followed up to a task body)")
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
    print(f"## writers ({len(writers)}): each method of a service that writes its memory (= replaced whole, [] changed"
          " by item; async: the write can follow an await) with the tasks that reach it (inline calls followed up to a"
          " task body)")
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

  if "locks" in wanted:
    locks = sorted(((function, lock) for function in functions for lock in function.locks),
                   key=lambda item: (item[0].module.path, item[1][0]))
    print(f"## locks ({len(locks)}): each block that holds a lock or a database transaction and what it calls"
          " (* requests work, checks or publishes; ! held across a call out of the manager; ~ an asyncio lock held"
          " across one, which its other awaiters wait on, never the loop)")
    for function, (line, lock, called, *across) in locks:
      mark = "~" if line in function.async_locks else "!"
      print(f"{function.module.path}:{line}  {function.name}  with {lock}: {marked(called)}"
            f"{f'  {mark} across ' + ', '.join(across[0]) if across else ''}")
    print()

  if "readers" in wanted:
    readers = sorted((function for function in functions if function.queue_reads and function.module.name != "utils/queue"),
                     key=lambda f: f.where)
    print(f"## readers ({len(readers)}): what reads the queue, and the params it reads")
    for function in readers:
      params = f"  params: {', '.join(sorted(function.params_read))}" if function.params_read else ""
      print(f"{function.where}  {function.name}  {', '.join(sorted(function.queue_reads))}{params}")
    cancels = sorted(((function, node) for function in functions for kind, name, _, node, argument in function.calls
                      if name == "cancel_tasks" and argument is None), key=lambda item: (item[0].module.path, item[1].lineno))
    print(f"### cancels ({len(cancels)}): each cancel, and the queued tasks its scope can match (by the builders of"
          " their scopes): a task with a scope per item has several subjects; writes are the rows its request wrote")
    for function, node in cancels:
      arguments = [*node.args, *(keyword.value for keyword in node.keywords)]
      held = "; ".join(filter(None, (explain(function, argument) for argument in arguments)))
      print(f"{function.module.path}:{node.lineno}  {function.name}  {segment(function.module.source, node, 90)}"
            f"{'  [' + held + ']' if held else ''}")
      scope = next((keyword.value for keyword in node.keywords if keyword.arg == "scope"),
                   node.args[2] if len(node.args) > 2 else None)
      if scope is None:
        continue
      names = builders(held_values(function, scope))
      for site, task, scopes, built, several, writes in sorted(entries):
        if names & built:
          print(f"    ↦ {site}  task={task}  scopes={scopes}{'  several subjects' if several else ''}"
                f"{'  writes=' + ', '.join(writes) if writes else ''}")
    print()

  if "facts" in wanted:
    print("## facts: each Fact and what its callback calls (* requests work, checks or publishes)")
    for function in functions:
      for line, node in function.facts:
        source, keywords = function.module.source, {keyword.arg: keyword.value for keyword in node.keywords}
        compute = segment(source, node.args[0], 70) if node.args else "—"
        print(f"{function.module.path}:{line}  {function.name}  compute={compute}"
              f"{'  source=' + segment(source, keywords['source'], 40) if 'source' in keywords else ''}")
        callback = keywords.get("on_change")
        for target in task_bodies(resolve, function, callback) if callback is not None else ():
          print(f"    on_change {target.name}: {marked(sorted({name for _, name, _, _, _ in target.calls}))}")
    checks = sorted(((function, check) for function in functions for check in function.fact_checks),
                    key=lambda item: (item[0].module.path, item[1][0]))
    print(f"### checks ({len(checks)}): where a Fact is checked")
    for function, (line, receiver) in checks:
      print(f"{function.module.path}:{line}  {function.name}  {receiver}.check()")
    print()

  if "decisions" in wanted:
    decisions = sorted((function for function in functions if function.module.path.endswith("/decisions.py")
                        and function.owner is None and function.parent is None and not function.node.name.startswith("_")),
                       key=lambda f: f.where)
    print(f"## decisions ({len(decisions)}): each decision and the functions that use it")
    for function in decisions:
      users = sorted(caller.name for caller in callers.get(function, ()))
      print(f"{function.where}  {function.name}  ← {', '.join(users) or 'no caller found'}")
    comparisons = sorted(((function, item) for function in functions for item in function.comparisons),
                         key=lambda item: (item[0].module.path, item[1][0]))
    print(f"### an owner's raw fact compared in a workflow or route ({len(comparisons)})")
    for function, (line, text_) in comparisons:
      print(f"{function.module.path}:{line}  {function.name}  {text_}")
    compared = set().union(*(function.compared for function in functions))
    read_off = sorted(((function, item) for function in functions for item in function.read_off if item[1] in compared),
                      key=lambda item: (item[0].module.path, item[1][0]))
    print(f"### the same facts compared off a value that holds them ({len(read_off)})")
    for function, (line, _, text_) in read_off:
      print(f"{function.module.path}:{line}  {function.name}  {text_}")
    fields = set().union(*(function.module.record_fields for function in functions if function.module.owns_service))
    records = sorted(((function, item) for function in functions for item in function.read_off
                      if item[1] in fields and item[1] not in compared),
                     key=lambda item: (item[0].module.path, item[1][0]))
    print(f"### a field of a service's record compared in a workflow or route ({len(records)})")
    for function, (line, attribute, text_) in records:
      print(f"{function.module.path}:{line}  {function.name}  .{attribute}: {text_}")
    returned = sorted(((function, item) for function in functions for item in function.returned),
                      key=lambda item: (item[0].module.path, item[1][0]))
    print(f"### a value a service's call returned, compared in a workflow or route ({len(returned)})")
    for function, (line, text_) in returned:
      print(f"{function.module.path}:{line}  {function.name}  {text_}")


if __name__ == "__main__":
  main()
