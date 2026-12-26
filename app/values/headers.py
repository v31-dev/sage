from values.references import REFERENCE, env_levels, fill
from values.routing import unreadable

# Sage's strict security headers, the manager's own and every application's default: a permission is granted only by
# the one that sends them, over these. Inline styles are allowed, which charts and frameworks such as Vue insert, and
# so are images and workers from `blob:` URLs, which only the page's own script makes.
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                               "img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; worker-src 'self' blob:; "
                               "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'; "
                               "upgrade-insecure-requests",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Strict-Transport-Security": "max-age=63072000",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=(), serial=(), bluetooth=(), "
                          "midi=(), display-capture=()",
}

# The security headers an application may send itself instead of Sage: a CSP can hold a nonce, a hash or a
# per-request address, which a static header can't.
APPLICATION_OWN_HEADERS = ("Content-Security-Policy",)


def response_headers(changes: dict | None) -> dict[str, str]:
  """What the application's HTTP names send: Sage's security headers with the application's changes over them, less
  those the application sends itself."""
  return {name: value for name, value in {**SECURITY_HEADERS, **(changes or {})}.items() if value is not None}


def refers_to_env(changes: dict | None) -> bool:
  """Whether any of the application's changes to its response headers holds a reference."""
  return any(REFERENCE.search(value) for value in (changes or {}).values() if value is not None)


def resolve_response_headers(changes: dict | None, env: str = "", project_env: str = "",
                             global_env: str = "") -> tuple[dict[str, str], str | None]:
  """What the application's HTTP names send, its references filled from the env values saved now, not those deployed;
  and why they can't be sent, when a reference isn't set, a header is left blank (which Traefik would take as removing
  it), or a filled value holds characters that can't be sent (control characters, non-ASCII, or `{{`)."""
  headers = response_headers(changes)
  if not refers_to_env(changes):
    return headers, None
  _, levels, _ = env_levels(env, project_env, global_env)
  filled = {name: fill(value, levels, f"header {name}") for name, value in headers.items()}
  problems = []
  if missing := dict.fromkeys(reference for _, unset in filled.values() for reference in unset):
    problems.append(f"these references aren't set: {', '.join(missing)}")
  if blank := [name for name, (value, _) in filled.items() if not value.strip()]:
    problems.append(f"these headers are blank once their references are filled in: {', '.join(blank)}")
  if bad := [f"{name} ({found!r})" for name, (value, _) in filled.items()
             if (found := "\n" if "\n" in value else unreadable(value)) is not None]:
    problems.append(f"these headers contain characters that can't be sent: {', '.join(bad)}")
  return {name: value for name, (value, _) in filled.items()}, "; ".join(problems) or None
