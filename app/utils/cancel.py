import asyncio
import contextlib
import threading
from contextlib import contextmanager
from contextvars import ContextVar


class TaskCancelled(BaseException):
  """Raised at cooperative cancellation points when a running task's token is cancelled."""

  def __init__(self, shutdown: bool = False):
    super().__init__("interrupted by shutdown" if shutdown else "cancelled")
    self.shutdown = shutdown


class CancelToken:
  """Cooperative cancellation signal for a running queue task."""

  def __init__(self, loop: asyncio.AbstractEventLoop):
    self._loop = loop
    self._lock = threading.Lock()
    self._cancelled = False
    self._shutdown = False
    self._shield_depth = 0
    self._event = asyncio.Event()

  @property
  def cancelled(self) -> bool:
    with self._lock:
      return self._cancelled

  @property
  def shutdown(self) -> bool:
    with self._lock:
      return self._shutdown

  @property
  def shielded(self) -> bool:
    with self._lock:
      return self._shield_depth > 0

  def cancel(self, *, shutdown: bool = False):
    with self._lock:
      if self._cancelled:
        return
      self._cancelled = True
      self._shutdown = shutdown
    with contextlib.suppress(RuntimeError):
      self._loop.call_soon_threadsafe(self._event.set)

  def check(self):
    with self._lock:
      if self._cancelled and self._shield_depth == 0:
        raise TaskCancelled(shutdown=self._shutdown)

  async def wait(self):
    await self._event.wait()

  @contextmanager
  def shield(self):
    with self._lock:
      self._shield_depth += 1
    try:
      yield
    finally:
      with self._lock:
        self._shield_depth -= 1


cancel_token: ContextVar[CancelToken | None] = ContextVar("cancel_token", default=None)


def check_cancelled():
  if (token := cancel_token.get()) is not None:
    token.check()


@contextmanager
def shield_cancel():
  if (token := cancel_token.get()) is not None:
    with token.shield():
      yield
  else:
    yield


async def cancellable_sleep(seconds: float):
  token = cancel_token.get()
  if token is None or token.shielded:
    await asyncio.sleep(seconds)
    return
  token.check()
  try:
    await asyncio.wait_for(token.wait(), seconds)
  except TimeoutError:
    return
  token.check()
