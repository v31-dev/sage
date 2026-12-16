import os
import queue
import socket
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import httpx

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
