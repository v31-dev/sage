import pytest

from values.headers import SECURITY_HEADERS, resolve_response_headers


def test_the_security_headers_grant_no_permission_but_inline_styles_and_the_pages_own_blobs():
  policy = {part.split()[0]: part.split()[1:] for part in SECURITY_HEADERS["Content-Security-Policy"].split(";")}
  assert policy["style-src"] == ["'self'", "'unsafe-inline'"]
  assert policy["img-src"] == ["'self'", "data:", "blob:"] and policy["worker-src"] == ["'self'", "blob:"]
  assert all("'unsafe-inline'" not in sources and "*" not in sources
             for directive, sources in policy.items() if directive != "style-src")
  assert policy["frame-ancestors"] == ["'none'"] and SECURITY_HEADERS["X-Frame-Options"] == "DENY"
  assert all(feature.endswith("=()") for feature in SECURITY_HEADERS["Permissions-Policy"].split(", "))


def test_response_headers_are_filled_from_every_level_and_other_dollars_stay():
  headers, refusal = resolve_response_headers(
      {"Content-Security-Policy": "img-src ${app.SRC} ${GLOBAL.HOST}", "X-Raw": "${OTHER} $x"},
      env="SRC=${project.SITE}/a", project_env="SITE=https://${global.HOST}", global_env="HOST=cdn.test",
  )
  assert refusal is None
  assert headers["Content-Security-Policy"] == "img-src https://cdn.test/a cdn.test"
  assert (headers["X-Raw"], headers["X-Frame-Options"]) == ("${OTHER} $x", "DENY")


def test_a_response_header_with_a_reference_not_set_or_blank_says_why():
  _, refusal = resolve_response_headers(
      {"X-A": "${app.NONE}", "X-Frame-Options": "${app.EMPTY}"}, env="EMPTY=",
  )
  assert "${app.NONE} in header X-A" in refusal and "X-Frame-Options" in refusal


@pytest.mark.parametrize("value", ["a\x00b", "a\x1bb", "{{nonce}}", "caf\u00e9", "hi \U0001f600"])
def test_a_response_header_filled_with_characters_that_cannot_be_sent_is_refused(value):
  _, refusal = resolve_response_headers({"X-V": "${app.V}"}, env=f"V={value}")
  assert refusal is not None and "can't be sent" in refusal and "X-V" in refusal
