import os
from pathlib import Path

import pytest

CONFTEST = Path(__file__).with_name("conftest.py")

XFAIL = {
    "a marker on a failing test": "@pytest.mark.xfail(reason='bug')\ndef test_it():\n  assert False",
    "a marker on a passing test": "@pytest.mark.xfail(reason='bug')\ndef test_it():\n  assert True",
    "a strict marker": "@pytest.mark.xfail(strict=True, reason='bug')\ndef test_it():\n  assert False",
    "a call": "def test_it():\n  pytest.xfail('bug')",
}


@pytest.fixture
def run(pytester, monkeypatch):
  """Runs a test file in a nested pytest session that has this suite's conftest."""
  monkeypatch.setattr(os, "environ", os.environ.copy())
  pytester.makeconftest(CONFTEST.read_text())

  def run(source):
    pytester.makepyfile(f"import pytest\n\n\n{source}\n")
    return pytester.runpytest_inprocess("-p", "no:cacheprovider", "-p", "no:asyncio")

  return run


@pytest.mark.parametrize("source", XFAIL.values(), ids=XFAIL.keys())
def test_an_expected_failure_fails_the_run(run, source):
  result = run(source)

  result.assert_outcomes(failed=1)
  assert result.ret == pytest.ExitCode.TESTS_FAILED
  result.stdout.fnmatch_lines(["*xfail is not allowed, fix the bug instead (bug)*"])


# A marker is applied as the test is set up, so pytest reports its failure as an error.
SKIPS = {
    "an unconditional marker": ("@pytest.mark.skip(reason='later')\ndef test_it():\n  assert False",
                                {"errors": 1}, "*an unconditional skip is not allowed*"),
    "a marker without a reason": ("@pytest.mark.skip\ndef test_it():\n  assert False",
                                  {"errors": 1}, "*an unconditional skip is not allowed*"),
    "a call without a reason": ("def test_it():\n  pytest.skip()", {"failed": 1}, "*a skip must say which tool is missing*"),
}


@pytest.mark.parametrize("source, outcome, said", SKIPS.values(), ids=SKIPS.keys())
def test_a_skip_that_is_not_for_a_missing_tool_fails_the_run(run, source, outcome, said):
  result = run(source)

  result.assert_outcomes(**outcome)
  assert result.ret == pytest.ExitCode.TESTS_FAILED
  result.stdout.fnmatch_lines([said])


def test_a_conditional_skip_with_its_reason_is_allowed(run):
  result = run("@pytest.mark.skipif(True, reason='nft is not installed')\ndef test_it():\n  assert False")

  result.assert_outcomes(skipped=1)
  assert result.ret == pytest.ExitCode.OK


def test_a_skip_for_something_missing_is_still_allowed(run):
  result = run("def test_it():\n  pytest.skip('openssl is not installed')")

  result.assert_outcomes(skipped=1)
  assert result.ret == pytest.ExitCode.OK
