"""Shared with the UI service tests. Only direct object returns and empty responses have an unambiguous shape."""
import ast
import json
from pathlib import Path

APP = Path(__file__).resolve().parents[2]


def response_keys(module="api", prefix=""):
  tree = ast.parse((APP / f"{module}.py").read_text())
  routers = {alias.asname: node.module.replace(".", "/") for node in tree.body if isinstance(node, ast.ImportFrom)
             for alias in node.names if alias.name == "router"}
  for node in tree.body:
    if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
      call = node.value
      if isinstance(call.func, ast.Attribute) and call.func.attr == "include_router":
        suffix = next(k.value.value for k in call.keywords if k.arg == "prefix")
        yield from response_keys(routers[call.args[0].id], prefix + suffix)
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
      continue
    for route in node.decorator_list:
      if not isinstance(route, ast.Call) or not ast.unparse(route.func).startswith("router."):
        continue
      key = f"{route.func.attr.upper()} {prefix}{route.args[0].value}"
      if any(k.arg == "status_code" and k.value.value == 204 for k in route.keywords):
        yield key, []
      else:
        returns = [stmt.value for stmt in ast.walk(node) if isinstance(stmt, ast.Return)]
        if len(returns) == 1 and isinstance(returns[0], ast.Dict) and all(isinstance(k, ast.Constant) for k in returns[0].keys):
          yield key, sorted(k.value for k in returns[0].keys)


def test_simple_response_keys_match_the_ui_contract():
  assert dict(response_keys()) == json.loads(Path(__file__).with_name("response_keys.json").read_text())
