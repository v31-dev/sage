import json
import logging

from fastapi import APIRouter, HTTPException, Request, Response

import config
from services.db.models import Worker
from services.manager import Manager
from services.metrics import Metrics
from services.worker_reports import WorkerReports, parse_batch
from utils.api import read_body
from utils.logging import NO_ACCESS_LOG

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post("/report", openapi_extra=NO_ACCESS_LOG)  # a report every few seconds from each worker
async def telegraf_report(request: Request):
  hostname = request.headers.get("x-node-name", "")
  body = await read_body(request, config.REPORT_MAX_BYTES, "Report too large.")
  # After the last await: a restore can't start between this check and the database work below.
  if Manager().task_state() == "restoring":
    raise HTTPException(status_code=503, detail="Sage is restoring a backup.")
  try:
    known = Worker.get_or_none(Worker.hostname == hostname) is not None
  except ValueError:  # not a name a worker can have
    known = False
  if not known:
    if WorkerReports().first_unknown(hostname):
      logger.warning(f"Ignoring reports from unknown worker {hostname!r}.")
    raise HTTPException(status_code=404, detail="Unknown worker.")

  try:
    gathers = parse_batch(json.loads(body))
  except ValueError as e:
    logger.warning(f"Rejected a malformed report from {hostname}: {e}")
    raise HTTPException(status_code=400, detail="Malformed report.")

  snapshots = WorkerReports().assemble(hostname, gathers)
  arrival = WorkerReports().accept(hostname, snapshots)
  if arrival is not None and arrival.resumed:
    logger.info(f"Receiving reports from {hostname}.")
  Metrics().ingest(hostname, snapshots)
  if arrival is not None and (arrival.changed or arrival.health):
    Manager().containers_reported(hostname, arrival.changed, arrival.health)
  if arrival is not None:
    Manager().worker_reported(hostname)
  return Response(status_code=204)
