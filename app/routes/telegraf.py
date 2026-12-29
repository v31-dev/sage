import json
import logging

from fastapi import APIRouter, HTTPException, Request, Response

import config
from services.manager import Manager
from services.metrics import Metrics
from services.worker_reports import WorkerReports, parse_batch
from services.workers.state import may_report
from utils.api import read_body
from utils.logging import NO_ACCESS_LOG

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post("/report", openapi_extra=NO_ACCESS_LOG)  # a report every few seconds from each worker
async def telegraf_report(request: Request):
  hostname = request.headers.get("x-node-name", "")
  body = await read_body(request, config.REPORT_MAX_BYTES, "Report too large.")
  # After the last await: a restore can't start between this check and the database work below.
  if Manager().is_restoring():
    raise HTTPException(status_code=503, detail="Sage is restoring a backup.")
  if not may_report(hostname, request.headers.get("x-node-id", "")):
    if WorkerReports().first_unknown(hostname):
      logger.warning(f"Ignoring reports sent as {hostname!r}: they aren't from that worker's machine as last set up, or it is broken.")
    raise HTTPException(status_code=404, detail="Not a worker's machine.")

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
  if arrival is not None and arrival.changed:
    Manager().containers_reported(hostname, arrival.changed)
  if arrival is not None:
    Manager().worker_reported(hostname)
  return Response(status_code=204)
