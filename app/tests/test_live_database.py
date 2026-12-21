"""Direct access to the development database outside the manager is read-only, including in tests."""
import ast
import posixpath
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest


def _path(expr, names):
  """Literal paths, their local names and simple joins. A computed path still needs review."""
  if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
    return expr.value
  if isinstance(expr, ast.Name):
    return names.get(expr.id)
  if isinstance(expr, ast.JoinedStr):
    parts = [_path(part.value if isinstance(part, ast.FormattedValue) else part, names) for part in expr.values]
    return "".join(parts) if None not in parts else None
  if isinstance(expr, ast.BinOp) and isinstance(expr.op, (ast.Add, ast.Div)):
    left, right = _path(expr.left, names), _path(expr.right, names)
    if left is not None and right is not None:
      return left + right if isinstance(expr.op, ast.Add) else posixpath.join(left, right)
  if isinstance(expr, ast.Call):
    name = ast.unparse(expr.func).split(".")[-1]
    if name in {"Path", "str", "join", "joinpath"}:
      parts = [_path(arg, names) for arg in expr.args]
      if name == "joinpath" and isinstance(expr.func, ast.Attribute):
        parts.insert(0, _path(expr.func.value, names))
      if parts and None not in parts:
        return posixpath.join(*parts)


def _unsafe_access(source):
  tree = ast.parse(source)
  names = {}
  for node in sorted(ast.walk(tree), key=lambda n: getattr(n, "lineno", 0)):
    if isinstance(node, (ast.Assign, ast.AnnAssign)):
      for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
        if isinstance(target, ast.Name):
          names[target.id] = _path(node.value, names)
    if not isinstance(node, ast.Call):
      continue
    method = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
    if method not in {"connect", "SqliteDatabase", "open", "write_text", "write_bytes", "unlink", "touch", "remove", "replace", "rename"}:
      continue
    keywords = {arg.arg: arg.value for arg in node.keywords}
    paths = node.args[:2] if method in {"replace", "rename"} else node.args[:1]
    if isinstance(node.func, ast.Attribute):
      paths.append(node.func.value)
    paths.extend(keywords.get(key) for key in ("database", "file", "path"))
    for expr in paths:
      path = _path(expr, names)
      if not path or "data-gitignore" not in path:
        continue
      uri = urlsplit(path)
      if Path(posixpath.normpath(unquote(uri.path))).parts[-2:] != ("data-gitignore", "data.db"):
        continue
      if method == "connect" and uri.scheme == "file" and parse_qs(uri.query).get("mode") == ["ro"]:
        flag = keywords.get("uri")
        if isinstance(flag, ast.Constant) and flag.value is True:
          continue
      if method == "open":
        args = node.args if isinstance(node.func, ast.Attribute) and expr is node.func.value else node.args[1:]
        mode = keywords.get("mode", args[0] if args else ast.Constant("r"))
        if _path(mode, names) in {"r", "rb", "rt"}:
          continue
      yield node.lineno
      break


def test_direct_access_to_the_live_database_is_read_only():
  app = Path(__file__).resolve().parents[1]
  violations = []
  for path in app.rglob("*.py"):
    if any(part.startswith(".") or part == "site-packages" for part in path.relative_to(app).parts):
      continue
    source = path.read_text()
    if "data-gitignore" in source:
      violations.extend(f"{path.relative_to(app)}:{line}" for line in _unsafe_access(source))
  assert not violations, violations


@pytest.mark.parametrize("code, unsafe", [
    ('sqlite3.connect("file:../data-gitignore/data.db?mode=ro", uri=True)', False),
    ('sqlite3.connect("file:../data-gitignore/data.db?mode=ro")', True),
    ('sqlite3.connect(database="file:data-gitignore/data.db?mode=rw", uri=True)', True),
    ('base = Path("..") / "data-gitignore"\nsqlite3.connect(base / "data.db")', True),
    ('open(os.path.join("data-gitignore", "data.db"), "wb")', True),
    ('Path("../data-gitignore/data.db").write_bytes(content)', True),
    ('sqlite3.connect(tmp_path / "data.db")', False),
])
def test_live_database_access_examples(code, unsafe):
  assert bool(list(_unsafe_access(code))) == unsafe
