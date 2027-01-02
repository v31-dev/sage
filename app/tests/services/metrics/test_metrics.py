import json
import logging
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import config
from services import worker_reports
from services.containers.placement import runtime_name
from services.db.models import Application, Container, Notification, Project, Worker
from services.metrics import Metrics
from services.metrics.peaks import MinutePeaks
from services.settings import Settings
from services.updates import UpdateSource
from tests.services.metrics.test_peaks import MINUTE, container, host, snapshot
from utils.common import utcnow


@pytest.fixture
def store(data_dir, db):
  """A Metrics with its shards in a temporary directory and no sampler thread."""
  (data_dir / "metrics").mkdir()
  metrics = Metrics.__new__(Metrics)
  metrics.lock = threading.RLock()
  metrics._dbs = {"metrics": {}}
  metrics._workers = {}
  metrics._newest = {}
  metrics._disk = {}
  metrics._peaks = MinutePeaks()
  metrics.db_path = data_dir
  yield metrics
  for shard in metrics._dbs["metrics"].values():
    shard["db"].close()


class TestQueryPeriodClock:
  """The buckets are UTC minutes, which the `Z` on every timestamp says, on any machine."""

  def write_minute(self, store, ts):
    WorkerMetrics = store.get_metrics_db("w1")["models"]["WorkerMetrics"]
    WorkerMetrics.create(ts=ts, cpu_pct=50.0, mem_used_mb=100, mem_cached_mb=10, disk_used_gb=1.0, net_rx_kbps=1.0, net_tx_kbps=2.0)

  @pytest.mark.parametrize("zone", ["UTC", "Asia/Kolkata", "America/Los_Angeles"])
  def test_the_window_ends_at_the_current_utc_minute(self, store, clock, machine_timezone, zone):
    machine_timezone(zone)
    clock.set(datetime(2026, 10, 23, 10, 5, 30))
    self.write_minute(store, datetime(2026, 10, 23, 10, 4))

    rows = store.query_period("w1", "1h")["host"]

    assert len(rows) == 60
    assert rows[-1]["ts"] == "2026-10-23T10:05:00Z"
    assert [row["ts"] for row in rows if row["cpu_pct"] is not None] == ["2026-10-23T10:04:00Z"]

  @pytest.mark.parametrize("zone", ["UTC", "Asia/Kolkata", "America/Los_Angeles"])
  def test_a_containers_window_ends_at_the_current_utc_minute_too(self, store, clock, machine_timezone, zone):
    machine_timezone(zone)
    clock.set(datetime(2026, 10, 23, 10, 5, 30))
    ContainerMetrics = store.get_metrics_db("w1")["models"]["ContainerMetrics"]
    ContainerMetrics.create(name="demo-web", ts=datetime(2026, 10, 23, 10, 3), cpu_pct=5.0, mem_used_mb=50.0, net_rx_kbps=1.0, net_tx_kbps=1.0)

    rows = store.query_container_period("w1", "demo-web", "1h")

    assert len(rows) == 60
    assert rows[-1]["ts"] == "2026-10-23T10:05:00Z"
    assert [row["ts"] for row in rows if row["cpu_pct"] is not None] == ["2026-10-23T10:03:00Z"]


BATCH = json.loads((Path(__file__).parents[2] / "data" / "telegraf_batch.json").read_text())


class TestFlushWorker:
  def rows(self, store, model):
    return list(store.get_metrics_db("w1")["models"][model].select().dicts())

  def ingest_the_recorded_batch(self, store, clock):
    snapshots = [worker_reports.snapshot(metrics) for _, metrics in sorted(worker_reports.parse_batch(BATCH).items())]
    store.ingest("w1", snapshots)
    clock.set(snapshots[0].at.replace(second=0) + timedelta(minutes=1, seconds=5))
    return snapshots

  def test_a_gather_split_over_two_reports_writes_its_containers(self, store, clock):
    (first, gather), (_, later) = sorted(worker_reports.parse_batch(BATCH).items())
    stats = [m for m in gather if m["name"] in ("docker_container_cpu", "docker_container_mem", "docker_container_net")]
    head = {"metrics": [m for m in gather if m not in stats]}
    reports = worker_reports.WorkerReports()
    snapshots = (reports.assemble("w1", worker_reports.parse_batch(head))
                 + reports.assemble("w1", worker_reports.parse_batch({"metrics": stats + later})))
    store.ingest("w1", snapshots)
    clock.set(snapshots[0].at.replace(second=0) + timedelta(minutes=1, seconds=5))
    store.flush_worker("w1")
    assert {row["name"] for row in self.rows(store, "ContainerMetrics")} == {"web", "traefik"}

  def test_a_replay_of_an_hour_writes_every_minute(self, store, clock):
    store.ingest("w1", [snapshot(seconds, host(), container()) for seconds in range(-3540, 10, 10)])
    clock.set(MINUTE + timedelta(minutes=1, seconds=5))
    store.flush_worker("w1")
    assert (len(self.rows(store, "WorkerMetrics")), len(self.rows(store, "ContainerMetrics"))) == (60, 60)

  def test_the_completed_minute_is_written_as_one_row_of_peaks(self, store, clock):
    snapshots = self.ingest_the_recorded_batch(store, clock)
    store.flush_worker("w1")
    (row,) = self.rows(store, "WorkerMetrics")
    assert row["ts"] == snapshots[0].at.replace(second=0)
    assert row["cpu_pct"] == pytest.approx(max(100 - s.host.cpu_idle_percent for s in snapshots), abs=0.01)
    assert row["mem_used_mb"] == max(s.host.mem_used for s in snapshots) // 1024**2
    assert row["net_rx_kbps"] > 0

  def test_the_load_averages_are_written_with_the_minute(self, store, clock):
    snapshots = self.ingest_the_recorded_batch(store, clock)
    store.flush_worker("w1")
    (row,) = self.rows(store, "WorkerMetrics")
    assert row["load_avg_1m"] == max(s.host.load1 for s in snapshots)
    assert row["load_avg_5m"] == max(s.host.load5 for s in snapshots)
    assert row["load_avg_15m"] == max(s.host.load15 for s in snapshots)

  def test_the_workers_size_is_written_once(self, store, clock):
    self.ingest_the_recorded_batch(store, clock)
    store.flush_worker("w1")
    (meta,) = self.rows(store, "WorkerMeta")
    assert (meta["cpu_cores"], meta["mem_total_mb"]) == (16, 30769758208 // 1024**2)

  def test_each_running_container_gets_a_row_and_a_stopped_one_does_not(self, store, clock):
    self.ingest_the_recorded_batch(store, clock)
    store.flush_worker("w1")
    assert sorted(row["name"] for row in self.rows(store, "ContainerMetrics")) == ["traefik", "web"]

  def test_each_minute_of_a_container_is_a_row_of_its_own(self, store, clock):
    store.ingest("w1", [snapshot(0, host(), container(cpu=40.0)), snapshot(60, host(), container(cpu=80.0))])
    clock.set(MINUTE + timedelta(minutes=2))
    store.flush_worker("w1")
    assert [(row["ts"], row["cpu_pct"]) for row in self.rows(store, "ContainerMetrics")] == [
        (MINUTE, 10.0), (MINUTE + timedelta(minutes=1), 20.0)]

  def test_the_minute_in_progress_is_left_to_keep_accumulating(self, store, clock):
    snapshots = self.ingest_the_recorded_batch(store, clock)
    clock.set(snapshots[0].at.replace(second=0) + timedelta(seconds=30))
    store.flush_worker("w1")
    assert self.rows(store, "WorkerMetrics") == []
    clock.advance(timedelta(minutes=1))
    store.flush_worker("w1")
    assert len(self.rows(store, "WorkerMetrics")) == 1

  def test_a_minute_is_written_once_its_flush_has_run(self, store, clock):
    self.ingest_the_recorded_batch(store, clock)
    store.flush_worker("w1")
    store.flush_worker("w1")
    assert len(self.rows(store, "WorkerMetrics")) == 1

  def test_a_minute_missing_a_core_reading_is_not_written(self, store, clock):
    store.ingest("w1", [snapshot(0, host(idle=None))])
    clock.set(MINUTE + timedelta(minutes=1))
    store.flush_worker("w1")
    assert self.rows(store, "WorkerMetrics") == []

  def test_a_minute_without_a_network_rate_stores_zero(self, store, clock):
    store.ingest("w1", [snapshot(0, host(rx=5, tx=5))])
    clock.set(MINUTE + timedelta(minutes=1))
    store.flush_worker("w1")
    (row,) = self.rows(store, "WorkerMetrics")
    assert (row["net_rx_kbps"], row["net_tx_kbps"]) == (0.0, 0.0)

  def test_a_worker_that_never_reported_has_nothing_to_write(self, store, clock):
    assert store.flush_worker("w1") is None
    assert store._dbs["metrics"] == {}

  def test_it_returns_the_newest_row_it_wrote_with_the_machines_size(self, store, clock):
    self.ingest_the_recorded_batch(store, clock)
    minute = store.flush_worker("w1")
    (row,) = self.rows(store, "WorkerMetrics")
    (meta,) = self.rows(store, "WorkerMeta")
    assert minute == {**{key: value for key, value in row.items() if key != "id"},
                      "cpu_cores": meta["cpu_cores"], "mem_total_mb": meta["mem_total_mb"],
                      "disk_total_gb": meta["disk_total_gb"]}

  def test_it_returns_the_newest_of_the_minutes_it_wrote(self, store, clock):
    store.ingest("w1", [snapshot(0, host(idle=80)), snapshot(60, host(idle=50))])
    clock.set(MINUTE + timedelta(minutes=2))
    minute = store.flush_worker("w1")
    assert len(self.rows(store, "WorkerMetrics")) == 2
    assert (minute["ts"], minute["cpu_pct"]) == (MINUTE + timedelta(minutes=1), 50.0)

  def test_it_returns_nothing_while_the_minute_is_in_progress(self, store, clock):
    snapshots = self.ingest_the_recorded_batch(store, clock)
    clock.set(snapshots[0].at.replace(second=0) + timedelta(seconds=30))
    assert store.flush_worker("w1") is None

  def test_a_worker_that_went_quiet_is_dropped_once_written(self, store, clock):
    store.ingest("w1", [snapshot(0, host(), container())])
    clock.set(MINUTE + timedelta(minutes=1))
    store.flush_worker("w1")
    assert "w1" not in store._workers

  def test_a_worker_with_a_report_in_the_current_minute_is_kept(self, store, clock):
    store.ingest("w1", [snapshot(0), snapshot(70)])
    clock.set(MINUTE + timedelta(seconds=75))
    store.flush_worker("w1")
    assert "w1" in store._workers
    assert len(self.rows(store, "WorkerMetrics")) == 1

  def test_forget_drops_what_was_not_flushed(self, store, clock):
    self.ingest_the_recorded_batch(store, clock)
    store.forget("w1")
    store.flush_worker("w1")
    assert store._dbs["metrics"] == {}

  def test_the_rows_are_what_the_ui_queries_read(self, store, clock):
    snapshots = self.ingest_the_recorded_batch(store, clock)
    store.flush_worker("w1")
    clock.set(snapshots[0].at.replace(second=0) + timedelta(minutes=1))
    result = store.query_period("w1", "1h")
    assert [row["cpu_pct"] for row in result["host"] if row["cpu_pct"] is not None] != []
    assert {c[0]["name"] for c in result["containers"]} == {"traefik", "web"}


SIZE = {"cpu_cores": 4, "mem_total_mb": 8192, "disk_total_gb": 100.0}


class TestFlush:
  def host_cpu(self, store, hostname):
    return [row["cpu_pct"] for row in store.get_metrics_db(hostname)["models"]["WorkerMetrics"].select().dicts()]

  def test_the_managers_and_every_workers_completed_minutes_are_written(self, store, clock, signals):
    store._peaks.fold(MINUTE, {"cpu_pct": 12.0, "mem_used_mb": 100, "mem_cached_mb": 10, "disk_used_gb": 1.0}, SIZE)
    store.ingest("w1", [snapshot(0, host(idle=80))])
    store.ingest("w2", [snapshot(0, host(idle=60))])
    clock.set(MINUTE + timedelta(minutes=1))
    store.flush()
    assert {name: self.host_cpu(store, name) for name in ("manager", "w1", "w2")} == {
        "manager": [12.0], "w1": [20.0], "w2": [40.0]}

  def test_one_high_sample_in_a_minute_warns_even_after_five_low_ones(self, store, clock, signals, notices):
    store.ingest("w1", [snapshot(0, host(load5=2.8, mem_used=7 * 1024**3, disk_used=70 * 1024**3)),
                        *[snapshot(second, host()) for second in range(10, 60, 10)]])
    clock.set(MINUTE + timedelta(minutes=1))
    store.flush()
    page = "https://manager.core.example.test/workers/w1/metrics"
    assert notices() == [("warning", "Worker w1 disk usage reached 70.0%.", page),
                         ("warning", "Worker w1 memory usage reached 87.5%.", page),
                         ("warning", "Worker w1 five-minute load per core reached 70.0%.", page)]

  def test_a_spike_arriving_after_its_minute_was_flushed_warns_on_the_next_flush(self, store, clock, signals, notices):
    store.ingest("w1", [snapshot(40, host())])
    clock.set(MINUTE + timedelta(minutes=1))
    store.flush()
    assert notices() == []

    store.ingest("w1", [snapshot(50, host(mem_used=7 * 1024**3)), snapshot(60, host())])
    clock.advance(timedelta(minutes=1))
    store.flush()
    assert [text for _, text, _ in notices()] == ["Worker w1 memory usage reached 87.5%."]

  def test_a_delayed_flush_checks_both_completed_manager_minutes(self, store, clock, signals, notices):
    for offset, cpu, disk in [(0, 85, 10), (1, 20, 90)]:
      store._peaks.fold(MINUTE + timedelta(minutes=offset), {
          "cpu_pct": cpu, "mem_used_mb": 100, "mem_cached_mb": 10, "disk_used_gb": disk}, SIZE)
    clock.set(MINUTE + timedelta(minutes=2))
    store.flush()
    assert {text for _, text, _ in notices()} == {"Manager CPU usage reached 85.0%.", "Manager disk usage reached 90.0%."}

  def test_old_peaks_missing_capacity_and_high_worker_cpu_alone_do_not_warn(self, store, clock, signals, notices):
    store.ingest("w1", [snapshot(-120, host(load5=5, disk_used=90 * 1024**3)),
                        snapshot(0, host(idle=0, load5=2.79, disk_used=90 * 1024**3, disk_total=None))])
    clock.set(MINUTE + timedelta(minutes=1))
    store.flush()
    assert notices() == []

  def test_failed_shard_writes_do_not_silence_any_hosts_warnings(self, store, clock, signals, notices):
    store._peaks.fold(MINUTE, {"cpu_pct": 10, "mem_used_mb": 100, "mem_cached_mb": 0, "disk_used_gb": 99}, SIZE)
    for name in ("w1", "w2"):
      store.ingest(name, [snapshot(0, host(load5=4))])
    for name in ("manager", "w1"):
      store.get_metrics_db(name)["db"].execute_sql("PRAGMA query_only = 1")
    clock.set(MINUTE + timedelta(minutes=1))
    with pytest.raises(ExceptionGroup) as failed:
      store.flush()
    assert len(failed.value.exceptions) == 2
    assert [text for _, text, _ in notices()] == [
        "Manager disk usage reached 99.0%.", "Worker w1 five-minute load per core reached 100.0%.",
        "Worker w2 five-minute load per core reached 100.0%."]
    assert store.newest("w1") is None and store.newest("w2")["ts"] == MINUTE

  def test_saved_thresholds_apply_on_the_next_flush_without_a_channel(self, store, clock, signals, notices):
    settings = Settings()
    settings.set("notifications", {"memory_percent": "95", "disk_percent": "85", "load_percent": "80", "cpu_percent": "90"})
    for offset in (0, 1):
      minute = MINUTE + timedelta(minutes=offset)
      store._peaks.fold(minute, {"cpu_pct": 80, "mem_used_mb": 7000, "mem_cached_mb": 100, "disk_used_gb": 80}, SIZE)
      store.ingest("w1", [snapshot(offset * 60, host(load5=3))])
      clock.set(minute + timedelta(minutes=1))
      store.flush()
      if offset == 0:
        assert notices() == []
        settings.set("notifications", {"load_percent": "75", "cpu_percent": "80"})
    assert [text for _, text, _ in notices()] == ["Manager CPU usage reached 80.0%.", "Worker w1 five-minute load per core reached 75.0%."]

  def test_each_resource_repeats_on_its_own_schedule(self, store, clock, signals, notices):
    for offset, short, disk in [(0, 1, 1), (29, 1, 1), (30, 2, 1), (359, 3, 1), (360, 3, 2)]:
      minute = MINUTE + timedelta(minutes=offset)
      store._peaks.fold(minute, {"cpu_pct": 70 + offset % 10, "mem_used_mb": 7000, "mem_cached_mb": 100,
                                 "disk_used_gb": 71 + offset % 10}, SIZE)
      store.ingest("w1", [snapshot(offset * 60, host(load5=3))])
      clock.set(minute + timedelta(minutes=1))
      store.flush()
      keys = [row.key for row in Notification.select()]
      assert keys.count("disk:manager") == disk
      assert keys.count("cpu:manager") == keys.count("memory:manager") == keys.count("load:w1") == short
    assert ("warning", "Manager CPU usage reached 70.0%.", "https://manager.core.example.test/system") in notices()

  def test_an_application_container_close_to_its_own_limit_warns_by_name_every_six_hours(self, store, clock, signals, notices):
    worker = Worker.create(hostname="w1", subdomain="red")
    project = Project.create(name="demo", label="Demo")
    applications = [Application.create(project=project, name=name, label=name, image="img") for name in ("web", "db", "free")]
    web, db, free = [runtime_name(Container.create(application=application, worker=worker).id) for application in applications]
    gib = 1024**3
    for offset, count in [(0, 1), (359, 1), (360, 2)]:
      store.ingest("w1", [snapshot(offset * 60, host(), container(web, mem=gib * 9 // 10 + 1, limit=gib),
                                   container(db, mem=gib * 8 // 10, limit=gib), container(free, mem=7 * gib),
                                   container("vector", mem=99, limit=100), container("sage-0123456789abcdef", mem=99, limit=100))])
      clock.set(MINUTE + timedelta(minutes=offset + 1))
      store.flush()
      assert notices() == [("warning", "Demo / web on w1 memory usage reached 90.0% of its limit.",
                            "https://manager.core.example.test/applications/demo/web/metrics")] * count

  def test_memory_is_compared_with_the_limit_of_the_same_reading(self, store, clock, signals, notices):
    application = Application.create(project=Project.create(name="demo", label="Demo"), name="web", label="web", image="img")
    name = runtime_name(Container.create(application=application, worker=Worker.create(hostname="w1", subdomain="red")).id)
    store.ingest("w1", [snapshot(0, host(), container(name, mem=800, limit=1000)),
                        snapshot(10, host(), container(name, mem=100, limit=500, started_at=2))])
    clock.set(MINUTE + timedelta(minutes=1))
    store.flush()
    assert notices() == []

  def test_each_workers_newest_minute_is_kept_with_its_size_and_the_worker_list_is_told(self, store, clock, signals):
    store.ingest("w1", [snapshot(0, host(idle=80))])
    store.ingest("w2", [snapshot(0, host(idle=None))])
    clock.set(MINUTE + timedelta(minutes=1))
    store.flush()
    newest = store.newest("w1")
    assert (newest["ts"], newest["cpu_pct"], {key: newest[key] for key in SIZE}) == (MINUTE, 20.0, SIZE)
    assert store.newest("w2") is None
    assert signals == [(UpdateSource.WORKER_LIST, None), (UpdateSource.WORKER_ENTRY, "w1")]

  def test_a_flush_that_writes_none_for_a_worker_drops_its_newest_minute_and_says_so(self, store, clock, signals):
    store.ingest("w1", [snapshot(0, host(idle=80))])
    clock.set(MINUTE + timedelta(minutes=1))
    store.flush()
    signals.clear()
    clock.advance(timedelta(minutes=1))
    store.flush()
    assert store.newest("w1") is None
    assert signals == [(UpdateSource.WORKER_LIST, None), (UpdateSource.WORKER_ENTRY, "w1")]

  def test_a_flush_that_changes_no_newest_minute_says_nothing(self, store, clock, signals):
    clock.set(MINUTE + timedelta(minutes=1))
    store.flush()
    store.ingest("w1", [snapshot(70, host(idle=80))])
    store.flush()
    assert (store.newest("w1"), signals) == (None, [])

  def test_a_new_minute_is_a_change(self, store, clock, signals):
    store.ingest("w1", [snapshot(0, host(idle=80)), snapshot(60, host(idle=80))])
    clock.set(MINUTE + timedelta(minutes=1))
    store.flush()
    clock.advance(timedelta(minutes=1))
    store.flush()
    assert store.newest("w1")["ts"] == MINUTE + timedelta(minutes=1)
    assert signals.count((UpdateSource.WORKER_ENTRY, "w1")) == 2

  def test_a_removed_worker_has_no_newest_minute(self, store, clock, signals):
    store.ingest("w1", [snapshot(0, host(idle=80))])
    clock.set(MINUTE + timedelta(minutes=1))
    store.flush()
    store.forget("w1")
    assert store.newest("w1") is None


class TestQueriesSeeTheMinutesNotYetWritten:
  """A minute is written to the shard once it has ended; the charts and the list cards show the latest
  reading, so the queries add what is still in memory."""

  def hour(self, store, hostname="w1"):
    return store.query_period(hostname, "1h")

  def host_ts_with_data(self, result):
    return [row["ts"][11:16] for row in result["host"] if row["cpu_pct"] is not None]

  def test_the_minute_in_progress_is_shown_before_it_is_written(self, store, clock):
    store.ingest("w1", [snapshot(10, host(idle=80))])
    clock.set(MINUTE + timedelta(seconds=30))
    result = self.hour(store)
    assert result["host"][-1]["ts"] == "2026-10-23T10:05:00Z"
    assert result["host"][-1]["cpu_pct"] == 20.0
    assert store.get_metrics_db("w1")["models"]["WorkerMetrics"].select().count() == 0

  def test_a_completed_minute_that_is_not_written_yet_is_shown_too(self, store, clock):
    store.ingest("w1", [snapshot(-50, host(idle=70)), snapshot(10, host(idle=80))])
    clock.set(MINUTE + timedelta(seconds=30))
    assert self.host_ts_with_data(self.hour(store)) == ["10:04", "10:05"]

  def test_once_written_a_minute_comes_from_the_shard_and_is_not_shown_twice(self, store, clock):
    store.ingest("w1", [snapshot(-50, host(idle=70)), snapshot(10, host(idle=80))])
    clock.set(MINUTE + timedelta(seconds=30))
    store.flush_worker("w1")
    result = self.hour(store)
    assert len(result["host"]) == 60
    assert self.host_ts_with_data(result) == ["10:04", "10:05"]
    assert [row["cpu_pct"] for row in result["host"] if row["cpu_pct"] is not None] == [30.0, 20.0]

  def test_a_minute_that_is_written_and_still_filling_shows_the_memory_not_the_old_row(self, store, clock):
    WorkerMetrics = store.get_metrics_db("w1")["models"]["WorkerMetrics"]
    WorkerMetrics.create(ts=MINUTE, cpu_pct=1.0, mem_used_mb=1, mem_cached_mb=1, disk_used_gb=1.0, net_rx_kbps=0, net_tx_kbps=0)
    store.ingest("w1", [snapshot(10, host(idle=50))])
    clock.set(MINUTE + timedelta(seconds=30))
    assert self.hour(store)["host"][-1]["cpu_pct"] == 50.0

  def test_the_latest_view_has_the_minute_before_in_the_first_seconds_of_a_minute(self, store, clock):
    store.ingest("w1", [snapshot(-10, host(idle=80))])
    clock.set(MINUTE + timedelta(seconds=3))
    rows = store.query_period("w1", "1m")["host"]
    assert [(row["ts"][11:16], row["cpu_pct"]) for row in rows] == [("10:04", 20.0), ("10:05", None)]

  def test_a_pending_minute_older_than_the_window_is_left_out(self, store, clock):
    store.ingest("w1", [snapshot(-240, host(idle=80))])
    clock.set(MINUTE + timedelta(seconds=30))
    assert self.host_ts_with_data(store.query_period("w1", "1m")) == []

  def test_a_minute_without_a_cpu_reading_is_not_shown(self, store, clock):
    store.ingest("w1", [snapshot(10, host(idle=None))])
    clock.set(MINUTE + timedelta(seconds=30))
    assert self.host_ts_with_data(self.hour(store)) == []

  def test_the_containers_in_memory_are_listed_with_their_latest_reading(self, store, clock):
    store.ingest("w1", [snapshot(10, host(), container("web", cpu=100.0), container("db", cpu=40.0))])
    clock.set(MINUTE + timedelta(seconds=30))
    series = self.hour(store)["containers"]
    assert [points[-1]["name"] for points in series] == ["db", "web"]
    assert [points[-1]["cpu_pct"] for points in series] == [10.0, 25.0]
    assert store.query_container_period("w1", "web", "1h")[-1]["cpu_pct"] == 25.0

  def test_a_container_written_and_one_in_memory_are_both_listed(self, store, clock):
    store.ingest("w1", [snapshot(-50, host(), container("old"))])
    clock.set(MINUTE + timedelta(seconds=30))
    store.flush_worker("w1")
    store.ingest("w1", [snapshot(40, host(), container("new"))])
    assert [points[-1]["name"] for points in self.hour(store)["containers"]] == ["new", "old"]

  def test_the_managers_own_minutes_in_memory_are_shown_too(self, store, clock):
    store._peaks.fold(MINUTE, {"cpu_pct": 12.0, "mem_used_mb": 100, "mem_cached_mb": 10, "disk_used_gb": 1.0,
                               "net_rx_kbps": 1.0, "net_tx_kbps": 2.0})
    clock.set(MINUTE + timedelta(seconds=30))
    last = store.query_period("manager", "1h")["host"][-1]
    assert (last["ts"], last["cpu_pct"], last["load_avg_1m"]) == ("2026-10-23T10:05:00Z", 12.0, None)

  def test_a_host_nothing_has_been_reported_for_has_no_rows(self, store, clock):
    clock.set(MINUTE + timedelta(seconds=30))
    assert self.host_ts_with_data(self.hour(store, "nobody")) == []


class TestLateReadings:
  def test_the_last_reading_of_a_minute_arriving_after_its_flush_keeps_the_peaks(self, store, clock):
    store.ingest("w1", [snapshot(10, host(idle=10, load5=3.0), container(cpu=360.0, mem=500 * 1024**2)), snapshot(40, host(), container())])
    clock.set(MINUTE + timedelta(minutes=1))
    store.flush_worker("w1")
    store.ingest("w1", [snapshot(50, host(idle=95, mem_used=2 * 1024**3), container(cpu=4.0))])

    def shown():
      result = store.query_period("w1", "1h")
      host_row, web = result["host"][-2], result["containers"][0][-2]
      return host_row["cpu_pct"], host_row["mem_used_mb"], host_row["load_avg_5m"], web["cpu_pct"], web["mem_used_mb"]

    assert shown() == (90.0, 2048, 3.0, 90.0, 500.0)
    clock.advance(timedelta(seconds=30))
    store.flush_worker("w1")
    assert shown() == (90.0, 2048, 3.0, 90.0, 500.0)

  def test_the_managers_minute_written_in_two_parts_keeps_its_peaks(self, store, clock):
    for cpu in (80, 5):
      store._peaks.fold(MINUTE, {"cpu_pct": cpu, "mem_used_mb": 100, "mem_cached_mb": 0, "disk_used_gb": 1}, SIZE)
      clock.set(MINUTE + timedelta(minutes=1))
      store.collect_self()
    (row,) = store.get_metrics_db("manager")["models"]["WorkerMetrics"].select().dicts()
    assert row["cpu_pct"] == 80


class TestContainerDisk:
  @pytest.fixture
  def name(self, db):
    application = Application.create(project=Project.create(name="demo", label="Demo"), name="web", label="web", image="img")
    return runtime_name(Container.create(application=application, worker=Worker.create(hostname="w1", subdomain="red")).id)

  def rows(self, store):
    return [(row["ts"], row["name"], row["cpu_pct"], row["disk_used_mb"])
            for row in store.get_metrics_db("w1")["models"]["ContainerMetrics"].select().dicts()]

  def test_every_minute_has_the_last_size_also_once_the_container_stopped(self, store, clock, name):
    store.record_disk("w1", {name: 12.5})
    store.ingest("w1", [snapshot(0, host(), container(name)), snapshot(60, host(), container(name, status="exited")), snapshot(120, host())])
    clock.set(MINUTE + timedelta(minutes=3))
    store.flush_worker("w1")
    later = [MINUTE + timedelta(minutes=offset) for offset in range(3)]
    assert sorted(self.rows(store)) == [(later[0], name, 25.0, 12.5), (later[1], name, None, 12.5), (later[2], name, None, 12.5)]
    series = store.query_container_period("w1", name, "1h")
    assert [point["disk_used_mb"] for point in series[-4:]] == [12.5, 12.5, 12.5, None]
    assert [points[0]["name"] for points in store.query_period("w1", "1h")["containers"]] == [name]

  def test_a_minute_reported_again_without_the_container_keeps_its_readings(self, store, clock, name):
    store.ingest("w1", [snapshot(0, host(), container(name))])
    clock.set(MINUTE + timedelta(minutes=1))
    store.flush_worker("w1")
    store.record_disk("w1", {name: 3.0})
    store.ingest("w1", [snapshot(50, host())])
    store.flush_worker("w1")
    assert self.rows(store) == [(MINUTE, name, 25.0, 3.0)]

  def test_a_later_size_replaces_a_larger_one_and_none_keeps_it(self, store, clock, name):
    clock.set(MINUTE + timedelta(minutes=1))
    for second, sizes in ((0, {name: 9.0}), (10, {name: 3.0}), (20, {})):
      store.record_disk("w1", sizes)
      store.ingest("w1", [snapshot(second, host(), container(name))])
      store.flush_worker("w1")
    assert self.rows(store) == [(MINUTE, name, 25.0, 3.0)]

  def test_nothing_held_of_a_worker_outlives_a_platform_restore(self, store, name):
    store.record_disk("w1", {name: 9.0})
    store.ingest("w1", [snapshot(0, host())])
    store.clear()
    assert store.disk_due("w1") and store._workers == {} == store._disk

  def test_a_silent_worker_and_a_container_no_longer_configured_get_none(self, store, clock, name):
    store.record_disk("w1", {name: 3.0, "sage-0123456789abcdef": 9.0})
    clock.set(MINUTE + timedelta(minutes=1))
    store.flush_worker("w1")
    assert self.rows(store) == []
    store.ingest("w1", [snapshot(0, host())])
    store.flush_worker("w1")
    assert [row[1] for row in self.rows(store)] == [name]

  def test_a_measurement_is_due_after_an_hour_or_once_dropped(self, store, monkeypatch):
    now = [100.0]
    monkeypatch.setattr("services.metrics.monotonic", lambda: now[0])
    assert store.disk_due("w1")
    store.record_disk("w1", {})
    now[0] += 3599
    assert not store.disk_due("w1")
    now[0] += 1
    assert store.disk_due("w1")
    store.record_disk("w1", {})
    store.drop_disk("w1")
    assert store.disk_due("w1")


class TestCleanup:
  def test_rows_past_the_retention_and_the_shards_of_hosts_gone_go(self, store, db, data_dir, monkeypatch, caplog):
    monkeypatch.setattr(config, "RETENTION_DAYS", 7)
    Worker.create(hostname="w1", subdomain="red")
    for hostname in ("w1", "gone"):
      models = store.get_metrics_db(hostname)["models"]
      for age in (8, 6):
        ts = utcnow() - timedelta(days=age)
        models["WorkerMetrics"].create(ts=ts, cpu_pct=1, mem_used_mb=1, mem_cached_mb=0, disk_used_gb=1, net_rx_kbps=0,
                                       net_tx_kbps=0)
        models["ContainerMetrics"].create(name="c", ts=ts, cpu_pct=1, mem_used_mb=1, net_rx_kbps=0, net_tx_kbps=0)

    with caplog.at_level(logging.INFO):
      store.cleanup()

    kept = store.get_metrics_db("w1")["models"]
    assert (kept["WorkerMetrics"].select().count(), kept["ContainerMetrics"].select().count()) == (1, 1)
    assert sorted(path.stem for path in (data_dir / "metrics").glob("*.db")) == ["w1"]
    assert "removed 1 worker rows, 1 container rows older than 7 days; dropped 1 orphaned shard(s)." in caplog.text
