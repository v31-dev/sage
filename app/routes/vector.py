import logging

from fastapi import APIRouter, HTTPException, Request, Response

import config
from services.logs import Logs
from services.workers.state import sent_by_worker
from utils.api import read_body
from utils.executor import LOGS_EXECUTOR, run_in_executor_with_context
from utils.logging import NO_ACCESS_LOG

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post("/logs", openapi_extra=NO_ACCESS_LOG)  # a push every 10 s from each worker
async def vector_logs(request: Request):
  """A worker's Vector pushes its lines here. It sends a batch again on a 5xx, as until its next setup when it sends no
  machine ID yet, and drops it on a 4xx, as when it isn't the worker's own machine."""
  hostname = request.headers.get("x-node-name", "")
  if not hostname:
    raise HTTPException(status_code=400, detail="No X-Node-Name.")
  own = sent_by_worker(hostname, request.headers.get("x-node-id", ""))
  if not own:
    raise HTTPException(status_code=503 if own is None else 404, detail="Not a worker's machine.")
  body = await read_body(request, config.LOG_INTAKE_MAX_BYTES, "Logs too large.")
  try:
    skipped = await run_in_executor_with_context(Logs().ingest, hostname, body, executor=LOGS_EXECUTOR)
  except Exception:
    raise HTTPException(status_code=503, detail="The logs could not be stored.")
  if skipped:
    logger.warning(f"Skipped {skipped} log lines from {hostname}: not events, or of a container with an invalid name.")
  return Response(status_code=204)
