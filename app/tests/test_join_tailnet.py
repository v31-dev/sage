import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "join_tailnet.sh"

# The node: its state, its address and whether each command works, from the test's environment.
TAILSCALE = """#!/bin/sh
echo "$*" >> "$CALLS"
case "$1" in
  status) echo "{\\"BackendState\\": \\"$STATE\\"}" ;;
  up) [ -z "$UP_FAILS" ] ;;
  ip) echo "$ADDRESS" ;;
  set) [ -z "$SET_FAILS" ] ;;
esac
"""


@pytest.fixture
def join(tmp_path):
  for name, content in {"tailscale": TAILSCALE, "sleep": "#!/bin/sh\n"}.items():
    (tmp_path / name).write_text(content)
    (tmp_path / name).chmod(0o755)
  calls = tmp_path / "calls"

  def run(**env):
    """The script's exit code, its output and the changes it asked of the node."""
    result = subprocess.run([SCRIPT], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=30, env={
        "PATH": f"{tmp_path}:{os.environ['PATH']}", "CALLS": str(calls), "STATE": "Running", "ADDRESS": "100.64.0.1",
        "TS_AUTH_KEY": "key", "TS_NAME": "sage", "ENCRYPTION_KEY": "e", "CLOUDFLARE_API_TOKEN": "c", "DOMAIN": "example.test", **env})
    asked = calls.read_text().splitlines() if calls.exists() else []
    return result.returncode, result.stdout, [call for call in asked if call.split()[0] in ("up", "set")]
  return run


def test_a_node_already_logged_in_never_uses_the_key(join):
  assert join() == (0, "", ["set --hostname=sage"])


def test_a_new_node_logs_in_with_the_key(join):
  assert join(STATE="NeedsLogin") == (0, "", ["up --auth-key=key --hostname=sage --timeout=120s", "set --hostname=sage"])


def test_a_refused_key_fails_with_what_to_check(join):
  code, output, _ = join(STATE="NeedsLogin", UP_FAILS="1")
  assert code == 1
  assert "[CRITICAL]" in output and "Could not join the tailnet with TS_AUTH_KEY" in output


def test_a_node_without_an_address_fails_with_its_state(join):
  code, output, changes = join(STATE="Stopped", ADDRESS="")
  assert (code, changes) == (1, [])
  assert "[CRITICAL]" in output and "This node is not on the tailnet (state: Stopped)" in output


def test_a_name_that_cannot_be_set_is_no_failure(join):
  code, output, _ = join(SET_FAILS="1")
  assert code == 0 and "could not set the tailnet machine name" in output


@pytest.mark.parametrize("name", ["TS_AUTH_KEY", "TS_NAME", "ENCRYPTION_KEY", "CLOUDFLARE_API_TOKEN", "DOMAIN"])
def test_a_missing_variable_fails_before_anything_is_asked_of_the_node(join, name):
  code, output, changes = join(**{name: ""})
  assert code != 0 and f"{name} must be set" in output and changes == []
