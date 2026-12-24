import os
import queue
import signal
import socket
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import httpx
import pytest

APP = Path(__file__).parent.parent

# The startup, run as `python main.py` runs it, with the setup of the domain held until the test says.
DRIVER = textwrap.dedent("""
    import asyncio, sys
    from types import SimpleNamespace

    import config
    config.HEALTHCHECK_PORT = int(sys.argv[1])
    import main
    from services.base import Singleton
    from services.cloudflare import Cloudflare
    from services.manager import Manager

    def setup_domain():
      sys.stdin.readline()
      raise RuntimeError("the zone is not found")

    Singleton._instances[Manager] = SimpleNamespace(setup_domain=setup_domain)
    Singleton._instances[Cloudflare] = SimpleNamespace(manager_hostname="manager.core.example.test")
    main.initialize_encryption = lambda key: None
    asyncio.run(main.main())
""")

READY_DRIVER = textwrap.dedent("""
    import asyncio, sys
    from types import SimpleNamespace

    import config
    config.HEALTHCHECK_PORT, config.DEV_API_PORT, config.INGEST_PORT = map(int, sys.argv[1:4])
    import main
    from services.base import Singleton
    from services.cloudflare import Cloudflare
    from services.manager import Manager

    Singleton._instances[Manager] = SimpleNamespace(setup_domain=lambda: None)
    Singleton._instances[Cloudflare] = SimpleNamespace(manager_hostname="manager.core.example.test")
    main.initialize_encryption = lambda key: None
    main.start_scheduler = lambda: None
    asyncio.run(main.main())
""")

# The API server alone, with one running task that ends when the test says, or a checkpoint that fails.
STOP_DRIVER = textwrap.dedent("""
    import asyncio, sys, threading
    from types import SimpleNamespace

    import uvicorn

    import main
    from services.base import Singleton
    from services.db.database import Database
    from services.manager import Manager
    from services.tailscale import Tailscale

    running = ["task"]
    fails = sys.argv[1] == "fails"

    async def close():
      print("closed", flush=True)

    def checkpoint():
      if fails:
        raise RuntimeError("disk I/O error")
      print("checkpointed", flush=True)

    Singleton._instances[Manager] = SimpleNamespace(
        stop_tasks=lambda: print("draining", flush=True), task_snapshot=lambda: {"running": list(running)})
    Singleton._instances[Tailscale] = SimpleNamespace(close=close)
    Singleton._instances[Database] = SimpleNamespace(checkpoint=checkpoint)

    def end_task():
      sys.stdin.readline()
      running.clear()

    async def app(scope, receive, send):
      pass

    async def serve():
      server = main.Server(uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="off", log_config=None))
      serving = asyncio.create_task(server.serve())
      while not server.started:
        await asyncio.sleep(0.01)
      print("serving", flush=True)
      await serving

    threading.Thread(target=end_task, daemon=True).start()
    asyncio.run(serve())
""")


def free_port() -> int:
  with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    return listener.getsockname()[1]


def health(port: int) -> httpx.Response | None:
  try:
    return httpx.get(f"http://127.0.0.1:{port}/health", timeout=1)
  except httpx.TransportError:
    return None


class TestStartup:
  def test_the_health_probe_is_answered_while_the_domain_is_set_up_and_a_failed_setup_still_exits(self):
    port = free_port()
    with subprocess.Popen([sys.executable, "-c", DRIVER, str(port)], cwd=APP, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as process:
      try:
        deadline = time.monotonic() + 20
        while (response := health(port)) is None:
          assert process.poll() is None, process.stdout.read()
          assert time.monotonic() < deadline, "the health server did not start"
          time.sleep(0.1)
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
        assert process.poll() is None

        process.stdin.write("go\n")
        process.stdin.flush()
        assert process.wait(20) == 1
        output = process.stdout.read()
        assert "[CRITICAL]" in output and "Could not set up manager.core.example.test: the zone is not found" in output
        assert "Sage is ready at" not in output
        assert health(port) is None
      finally:
        process.kill()

  def test_logs_the_ready_url_once_every_server_is_serving(self):
    health_port, api_port, ingest_port = free_port(), free_port(), free_port()
    with subprocess.Popen(
        [sys.executable, "-c", READY_DRIVER, str(health_port), str(api_port), str(ingest_port)],
        cwd=APP, env={**os.environ, "ENV": "development"}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True,
    ) as process:
      # A reader thread, since a timed wait on the pipe misses lines already in the stream's buffer.
      received: queue.Queue[str] = queue.Queue()

      def read_output():
        for line in process.stdout:
          received.put(line)

      reader = threading.Thread(target=read_output)
      reader.start()
      try:
        lines: list[str] = []
        deadline = time.monotonic() + 20
        ready = "Sage is ready at https://manager.core.example.test"
        while not any(ready in line for line in lines):
          try:
            lines.append(received.get(timeout=max(deadline - time.monotonic(), 0)))
          except queue.Empty:
            raise AssertionError(f"no ready line (exit code {process.poll()}):\n{''.join(lines)}")

        output = "".join(lines)
        assert f"127.0.0.1:{api_port}" in output and f"127.0.0.1:{ingest_port}" in output
        assert output.index(f"127.0.0.1:{api_port}") < output.index(ready)
        assert output.index(f"127.0.0.1:{ingest_port}") < output.index(ready)
        for port in (health_port, api_port, ingest_port):
          with socket.create_connection(("127.0.0.1", port), timeout=1):
            pass
      finally:
        process.kill()
        reader.join()


class TestStop:
  @pytest.fixture
  def sage(self, request):
    with subprocess.Popen([sys.executable, "-c", STOP_DRIVER, request.param], cwd=APP, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as process:
      # Ends the reads below should the process hang.
      timer = threading.Timer(30, process.kill)
      timer.start()
      try:
        self.read_until(process, "serving")
        process.send_signal(signal.SIGTERM)
        self.read_until(process, "draining")
        yield process
      finally:
        timer.cancel()
        process.kill()

  @staticmethod
  def read_until(process, text: str):
    lines = []
    for line in process.stdout:
      lines.append(line)
      if text in line:
        return
    raise AssertionError(f"no {text!r}:\n{''.join(lines)}")

  @staticmethod
  def end_task(process):
    process.stdin.write("end\n")
    process.stdin.flush()

  @pytest.mark.parametrize("sage", ["works"], indirect=True)
  def test_one_signal_waits_for_the_running_task_and_then_closes_everything(self, sage):
    with pytest.raises(subprocess.TimeoutExpired):
      sage.wait(1)
    self.end_task(sage)
    output = sage.stdout.read()
    assert sage.wait(10) == -signal.SIGTERM
    assert output.index("closed") < output.index("checkpointed")

  @pytest.mark.parametrize("sage", ["works"], indirect=True)
  def test_a_second_signal_exits_without_waiting_for_the_task(self, sage):
    sage.send_signal(signal.SIGTERM)
    output = sage.stdout.read()
    assert sage.wait(10) == -signal.SIGTERM
    assert "checkpointed" not in output

  @pytest.mark.parametrize("sage", ["fails"], indirect=True)
  def test_a_failure_at_its_end_is_logged_and_still_exits(self, sage):
    self.end_task(sage)
    output = sage.stdout.read()
    assert sage.wait(10) == -signal.SIGTERM
    assert "Stopping: could not finish cleanly" in output and "disk I/O error" in output
