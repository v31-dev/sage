import logging
import os

import socketio
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, RedirectResponse
from peewee import PeeweeException
from starlette.applications import Starlette
from starlette.datastructures import URL
from starlette.exceptions import HTTPException
from starlette.routing import Route
from starlette.staticfiles import StaticFiles

import config
from routes.backups import router as backups_router
from routes.domains import router as domains_router
from routes.env import router as env_router
from routes.info import router as info_router
from routes.notifications import router as notifications_router
from routes.projects import router as projects_router
from routes.requests import router as requests_router
from routes.settings import router as settings_router
from routes.tasks import router as tasks_router
from routes.updates import TOPICS, sio
from routes.workers import router as workers_router
from services.cloudflare import Cloudflare
from services.manager import Manager
from services.updates import Updates
from utils.api import CHANGES, RefuseOtherSites
from utils.db import unwritable
from utils.errors import Conflict
from values.headers import SECURITY_HEADERS

logger = logging.getLogger(__name__)

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)

# Where the Socket.IO server answers, in front of the API.
SOCKET_IO_PATH = "/api/socket.io"

# While Sage is paused, restoring or stopping, only reads are served: GETs, and pause/resume themselves.
_ALLOWED_WHILE_PAUSED = ("/api/settings/pause", "/api/settings/resume")
_REFUSALS = {
    "paused": "Sage is paused.",
    "restoring": "Sage is restoring a backup.",
    "stopping": "Sage is stopping.",
}


@app.middleware("http")
async def refuse_changes_unless_running(request: Request, call_next):
  if request.method in ("GET", "HEAD", "OPTIONS") or request.url.path in _ALLOWED_WHILE_PAUSED:
    return await call_next(request)
  if (state := Manager().task_state()) != "running":
    return JSONResponse(status_code=503, content={"detail": _REFUSALS[state]})
  # Counted in the same step as the check above: a platform restore is refused while any other change is in flight.
  with CHANGES.running():
    return await call_next(request)


@app.middleware("http")
async def send_the_managers_headers(request: Request, call_next):
  response = await call_next(request)
  response.headers.update(SECURITY_HEADERS)
  return response


@app.exception_handler(ValueError)
async def value_error_handler(request: Request, exc: ValueError):
  return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(LookupError)
async def lookup_error_handler(request: Request, exc: LookupError):
  # A KeyError or IndexError is a bug, not a missing resource: it stays a 500.
  if type(exc) is not LookupError:
    raise exc
  return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(Conflict)
async def conflict_handler(request: Request, exc: Conflict):
  return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(PeeweeException)
async def database_error_handler(request: Request, exc: PeeweeException):
  # Any other database error is a bug: it stays a 500.
  if (message := unwritable(exc)) is None:
    raise exc
  logger.error(f"{request.method} {request.url.path}: {message}")
  return JSONResponse(status_code=503, content={"detail": message})


class SpaStaticFiles(StaticFiles):
  """The UI's files, and `index.html` for any other path, which the UI's router takes. A built file under `assets/` has
  its content's hash in its name, so it is cached for good, and a missing one is a 404: a page still open from an
  earlier release asks for a chunk this one doesn't have. `index.html` is checked on every load, so a new release shows
  at once."""

  async def get_response(self, path: str, scope):
    if path == "api" or path.startswith("api/"):
      raise HTTPException(status_code=404)

    built = path.startswith("assets/")
    try:
      response = await super().get_response(path, scope)
    except HTTPException as exc:
      if exc.status_code != 404 or built:
        raise
      response = await super().get_response("index.html", scope)
    response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if built else "no-cache"
    return response


# Mount routes
app.include_router(info_router, prefix="/api")
app.include_router(backups_router, prefix="/api/backups")
app.include_router(settings_router, prefix="/api/settings")
app.include_router(workers_router, prefix="/api/workers")
app.include_router(domains_router, prefix="/api/domains")
app.include_router(projects_router, prefix="/api/projects")
app.include_router(env_router, prefix="/api/env")
app.include_router(notifications_router, prefix="/api/notifications")
app.include_router(tasks_router, prefix="/api/tasks")
app.include_router(requests_router, prefix="/api/requests")

if (config.STATIC_DIR / "index.html").is_file():
  app.mount("/", SpaStaticFiles(directory=config.STATIC_DIR, html=False, check_dir=False), name="ui")
else:
  @app.get("/")
  def health():
    return {"status": "ok"}


async def redirect_to_manager(request: Request):
  return RedirectResponse(
      str(request.url.replace(scheme="https", netloc=Cloudflare().manager_hostname)), status_code=308)


def manager_origin() -> str:
  return f"https://{Cloudflare().manager_hostname}"


# Plain HTTP only sends browsers to the manager's address: an address typed or a link followed, never another site's
# request.
app_redirect = RefuseOtherSites(Starlette(routes=[Route("/{path:path}", redirect_to_manager)]), manager_origin)


class OnlyManagerAddress:
  """Answers only at the manager's address: another name gets a redirect to it, or for a WebSocket a refusal."""

  def __init__(self, app):
    self.app = app

  async def __call__(self, scope, receive, send):
    if scope["type"] in ("http", "websocket") and not Cloudflare().is_manager_hostname(URL(scope=scope).hostname):
      if scope["type"] == "http":
        await (await redirect_to_manager(Request(scope, receive)))(scope, receive, send)
      else:
        await send({"type": "websocket.close", "code": 1008})
      return
    await self.app(scope, receive, send)


def build_asgi_app(only_manager_address: bool):
  """What the servers serve: the Socket.IO server in front of the API, to the manager's own pages only, and in
  production only at the manager's address https://TS_NAME.core.domain, other names for it redirecting (the tailnet
  name or IP, after a certificate warning)."""
  Updates().serve(TOPICS, jsonable_encoder)
  served = RefuseOtherSites(socketio.ASGIApp(sio, other_asgi_app=app, socketio_path=SOCKET_IO_PATH.lstrip("/")),
                            manager_origin)
  return OnlyManagerAddress(served) if only_manager_address else served


app_asgi = build_asgi_app(os.getenv("ENV") != "development")
