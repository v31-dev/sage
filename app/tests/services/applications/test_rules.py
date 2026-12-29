import re
from datetime import datetime
from itertools import islice

import pytest
from croniter import croniter

from services.applications.rules import (MAX_RESPONSE_HEADERS, apply_type, backup_schedule_cron, validate_backup_schedule, validate_cpu_limit,
                                         validate_dockerfile_path, validate_health_check, validate_image, validate_memory_limit, validate_repo,
                                         validate_response_headers)
from values.commands import validate_command
from values.headers import APPLICATION_OWN_HEADERS, SECURITY_HEADERS, response_headers
from values.mounts import check_mounts, validate_file_content, validate_file_path, validate_volume_path


@pytest.mark.parametrize("image", ["nginx", "nginx:1.27", "ghcr.io/org/app:v1.2", "registry.test:5000/app@sha256:abc123", "a_b-c.d", None, ""])
def test_an_image_reference_is_accepted(image):
  assert validate_image(image) == image


@pytest.mark.parametrize("image", ["-nginx", "nginx latest", "nginx;rm -rf /", "$(whoami)", "nginx\nlatest", "image`id`", "nginx'",
                                   "nginxé", "café:1", 123, [], {}])
def test_an_image_reference_with_odd_characters_is_refused(image):
  with pytest.raises(ValueError, match="Invalid image reference"):
    validate_image(image)


@pytest.mark.parametrize("repo", [
    "https://github.com/user/repo.git",
    "http://git.example.test/user/repo.git",
    "https://github.com/user/repo.git#main",
    "https://github.com/user/repo.git#release-1.2",
    "https://github.com/user/repo.git:sub/dir",
    "https://github.com/user/repo.git#main:sub/dir",
    None,
])
def test_a_repository_url_in_the_documented_format_is_accepted(repo):
  assert validate_repo(repo) == repo


@pytest.mark.parametrize("repo", [
    "git@github.com:user/repo.git",
    "https://github.com/user/repo",
    "https://github.com/repo.git",
    "https://github.com/group/sub/repo.git",
    "ftp://github.com/user/repo.git",
    "https://github.com/user/repo.git#",
    "https://github.com/user/repo.git extra",
    "https://github.com/user/repo.git\n--evil",
    "https://github.com/user/repo.git\n",
    "https://github.com/user/repo.git#main\n",
    "https://github.com/user/repö.git",
    123,
    [],
    {},
])
def test_any_other_repository_url_is_refused(repo):
  with pytest.raises(ValueError, match="Invalid Git repository URL"):
    validate_repo(repo)


@pytest.mark.parametrize("path", ["Dockerfile", "docker/Dockerfile.prod", "sub/dir/my file", None])
def test_a_dockerfile_path_without_control_characters_is_accepted(path):
  assert validate_dockerfile_path(path) == path


@pytest.mark.parametrize("path", ["Docker\nfile", "Docker\rfile", "Docker\x00file", "Docker\tfile", "Docker\x7ffile", 123])
def test_a_dockerfile_path_with_control_characters_is_refused(path):
  with pytest.raises(ValueError, match="Invalid Dockerfile path"):
    validate_dockerfile_path(path)


@pytest.mark.parametrize("command", [None, "", "   ", "echo hi", 'sh -c "echo ${app.MSG}"', "echo café ❤", 'sh -c "line1\nline2"'])
def test_a_valid_command_is_accepted(command):
  assert validate_command(command) == command


@pytest.mark.parametrize("command, message", [
    ('sh -c "echo hi', "Invalid command: No closing quotation"),
    ("sh -c 'echo hi", "Invalid command: No closing quotation"),
    ("echo \\", "Invalid command: No escaped character"),
    ("echo a\x00b", "NUL character"),
    ("echo 🚀", "Command can't contain an emoji: '🚀'"),
    (123, "Command must be text"),
])
def test_a_command_that_cant_be_deployed_is_refused(command, message):
  with pytest.raises(ValueError, match=message):
    validate_command(command)


def test_a_docker_application_builds_nothing():
  config = {"type": "docker", "image": "nginx", "repo": "https://github.com/user/repo.git", "path": "other/Dockerfile",
            "args": "A=1", "build_secrets": "S=1"}
  apply_type(config)
  assert config == {"type": "docker", "image": "nginx", "repo": None, "path": "Dockerfile", "args": None,
                    "build_secrets": None}


def test_a_git_application_pulls_no_image_and_keeps_its_build_inputs():
  config = {"type": "git", "image": "nginx", "repo": "https://github.com/user/repo.git", "path": "docker/Dockerfile",
            "args": "A=1", "build_secrets": "S=1"}
  apply_type(config)
  assert config == {"type": "git", "image": None, "repo": "https://github.com/user/repo.git", "path": "docker/Dockerfile",
                    "args": "A=1", "build_secrets": "S=1"}


@pytest.mark.parametrize("path, expected", [
    ("/data", "/data"), ("/var/lib/my_app-1", "/var/lib/my_app-1"), ("/a/.b/c..d", "/a/.b/c..d"), ("/data/", "/data"),
])
def test_an_absolute_path_is_accepted(path, expected):
  assert validate_volume_path(path) == expected


@pytest.mark.parametrize("path", [
    "data", "./data", "", None, "/", "///", "/data//sub", "//data", "/data/./sub", "/data/../sub", "/x/..",
    "/data:ro", "/data:/other", '/da"ta', "/da\nta", "/da\rta", "/da\x00ta", "/da\tta", "/da\x7fta",
    "/data//", "/my data", "/da$ta", "/da'ta", "/café", "/data/🚀",
])
def test_any_other_volume_path_is_refused(path):
  with pytest.raises(ValueError, match="Invalid volume path"):
    validate_volume_path(path)


@pytest.mark.parametrize("path", ["/app.conf", "/etc/nginx/nginx.conf", "/var/lib/my_app-1/.env", "/a/b..c"])
def test_an_absolute_path_to_a_file_is_accepted(path):
  assert validate_file_path(path) == path


@pytest.mark.parametrize("path", [
    "app.conf", "", None, "/", "/etc/", "/etc//app.conf", "//app.conf", "/etc/./app.conf",
    "/etc/../app.conf", "/etc/..", "/app.conf:ro", '/a"b', "/a\nb", "/a\x00b", "/a\tb", "/a\x7fb",
    "/my app.conf", "/a$b", "/café.conf", "/etc/🚀.conf",
])
def test_a_file_path_that_isnt_absolute_or_as_it_resolves_is_refused(path):
  with pytest.raises(ValueError, match="Invalid file path"):
    validate_file_path(path)


@pytest.mark.parametrize("content", ["", "  kept as written \n", "é" * (128 * 1024)])
def test_text_up_to_256_kib_is_a_files_content(content):
  assert validate_file_content(content) == content


@pytest.mark.parametrize("content, message", [
    (None, "must be text"), (1, "must be text"), ("\ud800", "must be UTF-8 text"),
    ("é" * (128 * 1024) + "x", "at most 256 KiB"),
])
def test_other_content_is_refused(content, message):
  with pytest.raises(ValueError, match=message):
    validate_file_content(content)


@pytest.mark.parametrize("volumes, files", [
    (["/data"], [("/data/app.conf", "")]),
    (["/data", "/var/cache"], [("/etc/app.conf", ""), ("/etc/app.conf.d", "")]),
    ([], [("/a", "x" * 512 * 1024), ("/b", "x" * 512 * 1024)]),
])
def test_files_beside_or_under_volumes_within_1_mib_can_all_be_mounted(volumes, files):
  check_mounts(volumes, files)


@pytest.mark.parametrize("volumes, files, message", [
    (["/data", "/data"], [], "Two volumes can't both be mounted at /data."),
    (["/data", "/data/"], [], "Two volumes can't both be mounted at /data."),
    (["/etc/app.conf"], [("/etc/app.conf", "")], "A file and a volume can't both be mounted at /etc/app.conf."),
    (["/etc/app.conf/"], [("/etc/app.conf", "")], "A file and a volume can't both be mounted at /etc/app.conf."),
    (["/etc/app.conf/x"], [("/etc/app.conf", "")], "Nothing can be mounted under the file /etc/app.conf."),
    ([], [("/etc/app.conf", ""), ("/etc/app.conf/x", "")], "Nothing can be mounted under the file /etc/app.conf."),
    ([], [("/a", "x" * 512 * 1024), ("/b", "x" * 512 * 1024 + "x")], "at most 1 MiB together"),
])
def test_a_mount_at_or_under_a_file_or_files_over_1_mib_are_refused(volumes, files, message):
  with pytest.raises(ValueError, match=re.escape(message)):
    check_mounts(volumes, files)


class TestBackupSchedule:
  def test_no_schedule_means_no_scheduled_backup(self):
    assert validate_backup_schedule(None) is None

  @pytest.mark.parametrize("value, kept", [
      ({"minute": 15, "interval": 6, "every": "hours"}, ["every", "interval", "minute"]),
      ({"minute": 0, "hour": 3, "every": "day"}, ["every", "hour", "minute"]),
      ({"minute": 0, "hour": 3, "weekday": 7, "every": "week"}, ["every", "weekday", "hour", "minute"]),
      ({"minute": 30, "hour": 23, "day": 28, "every": "month"}, ["every", "day", "hour", "minute"]),
  ])
  def test_a_schedule_of_each_kind_is_kept_with_its_fields_in_order(self, value, kept):
    schedule = validate_backup_schedule(value)
    assert schedule == value and list(schedule) == kept

  @pytest.mark.parametrize("value, message", [
      ("0 3 * * *", "every few hours, every day"),
      ({"every": "minutes", "interval": 5, "minute": 0}, "every few hours, every day"),
      ({"every": [], "hour": 3, "minute": 0}, "every few hours, every day"),
      ({"every": {}, "hour": 3, "minute": 0}, "every few hours, every day"),
      ({"every": 1, "hour": 3, "minute": 0}, "every few hours, every day"),
      ({"hour": 3, "minute": 0}, "every few hours, every day"),
      ({"every": "day", "hour": 3, "minute": 0, "weekday": 1}, "Unknown fields: weekday"),
      ({"every": "hours", "interval": 5, "minute": 0}, "every 1, 2, 3, 4, 6, 8 or 12 hours"),
      ({"every": "hours", "interval": 24, "minute": 0}, "every 1, 2, 3, 4, 6, 8 or 12 hours"),
      ({"every": "hours", "minute": 0}, "every 1, 2, 3, 4, 6, 8 or 12 hours"),
      ({"every": "hours", "interval": True, "minute": 0}, "every 1, 2, 3, 4, 6, 8 or 12 hours"),
      ({"every": "day", "hour": "3", "minute": 0}, "hour must be from 0 to 23"),
      ({"every": "day", "hour": 3.0, "minute": 0}, "hour must be from 0 to 23"),
      ({"every": "day", "hour": 24, "minute": 0}, "hour must be from 0 to 23"),
      ({"every": "day", "hour": 3, "minute": 60}, "minute must be from 0 to 59"),
      ({"every": "week", "weekday": 0, "hour": 3, "minute": 0}, "from 1 \\(Monday\\) to 7 \\(Sunday\\)"),
      ({"every": "month", "day": 29, "hour": 3, "minute": 0}, "day of the month must be from 1 to 28"),
  ])
  def test_any_other_value_is_refused(self, value, message):
    with pytest.raises(ValueError, match=message):
      validate_backup_schedule(value)

  @pytest.mark.parametrize("schedule, cron, runs", [
      ({"every": "hours", "interval": 1, "minute": 5}, "5 * * * *", ["2026-01-05 10:05", "2026-01-05 11:05"]),
      ({"every": "hours", "interval": 6, "minute": 15}, "15 */6 * * *", ["2026-01-05 12:15", "2026-01-05 18:15", "2026-01-06 00:15"]),
      ({"every": "day", "hour": 3, "minute": 0}, "0 3 * * *", ["2026-01-06 03:00", "2026-01-07 03:00"]),
      ({"every": "week", "weekday": 1, "hour": 3, "minute": 0}, "0 3 * * 1", ["2026-01-12 03:00", "2026-01-19 03:00"]),
      ({"every": "week", "weekday": 7, "hour": 3, "minute": 0}, "0 3 * * 0", ["2026-01-11 03:00", "2026-01-18 03:00"]),
      ({"every": "month", "day": 28, "hour": 3, "minute": 0}, "0 3 28 * *", ["2026-01-28 03:00", "2026-02-28 03:00"]),
  ])
  def test_a_schedule_runs_at_the_times_it_names_in_utc(self, schedule, cron, runs):
    # 2026-01-05 is a Monday.
    assert backup_schedule_cron(schedule) == cron
    following = croniter(backup_schedule_cron(schedule), datetime(2026, 1, 5, 9, 30))
    assert [run.strftime("%Y-%m-%d %H:%M") for run in islice(following.all_next(datetime), len(runs))] == runs


CUSTOM = {"mode": "custom", "command": "curl -f localhost/health || exit 1", "interval": 30, "timeout": 30, "retries": 3,
          "start_period": 0}


class TestHealthCheck:
  def test_no_check_runs_the_images_own(self):
    assert validate_health_check(None) is None

  def test_none_and_a_custom_check_are_kept_with_their_fields_in_order(self):
    assert validate_health_check({"mode": "none"}) == {"mode": "none"}
    check = validate_health_check({**dict(reversed(CUSTOM.items())), "command": "  curl -f localhost/health || exit 1 "})
    assert check == CUSTOM and list(check) == ["mode", "command", "interval", "timeout", "retries", "start_period"]

  def test_the_least_values_are_accepted(self):
    least = {**CUSTOM, "interval": 1, "timeout": 1, "retries": 1, "start_period": 0}
    assert validate_health_check(least) == least

  @pytest.mark.parametrize("value, message", [
      ("curl localhost", "the image's own, a custom one or none"),
      ({"mode": "image"}, "the image's own, a custom one or none"),
      ({"command": "true"}, "the image's own, a custom one or none"),
      ({"mode": "none", "command": "true"}, "Unknown fields: command"),
      ({**CUSTOM, "start_interval": 5}, "Unknown fields: start_interval"),
      ({**CUSTOM, "command": " "}, "needs its command, on one line"),
      ({**CUSTOM, "command": "true\nfalse"}, "needs its command, on one line"),
      ({key: value for key, value in CUSTOM.items() if key != "command"}, "needs its command, on one line"),
      ({**CUSTOM, "interval": 0}, "interval must be a whole number of seconds, at least 1"),
      ({**CUSTOM, "interval": 1.5}, "interval must be a whole number of seconds, at least 1"),
      ({**CUSTOM, "timeout": "30"}, "timeout must be a whole number of seconds, at least 1"),
      ({**CUSTOM, "retries": True}, "retries must be a whole number, at least 1"),
      ({**CUSTOM, "retries": 0}, "retries must be a whole number, at least 1"),
      ({**CUSTOM, "start_period": -1}, "start period must be a whole number of seconds, 0 or more"),
      ({key: value for key, value in CUSTOM.items() if key != "start_period"}, "start period must be a whole number"),
  ])
  def test_any_other_value_is_refused(self, value, message):
    with pytest.raises(ValueError, match=message):
      validate_health_check(value)


class TestResponseHeaders:
  def test_a_default_is_changed_spelled_as_sage_spells_it_and_trimmed(self):
    assert validate_response_headers({"content-security-policy": " default-src 'self' https://cdn.test "}) == {
        "Content-Security-Policy": "default-src 'self' https://cdn.test"}

  @pytest.mark.parametrize("name", ["X-Request-Source", "x-app-version"])
  def test_an_x_header_is_the_applications_own(self, name):
    assert validate_response_headers({name: "v1"}) == {name: "v1"}

  @pytest.mark.parametrize("headers", [
      None, {}, {"Set-Cookie": "a=b"}, {"Access-Control-Allow-Origin": "*"}, {"": "v"}, {"Bad Name": "v"},
      {"Permissions-Policy": None}, {"X-A": None}, {"X-A": "   "}, {"X-A": 3}, {"X-A": {"nested": "v"}},
      {"x-frame-options": " DENY "}, {"defaults": dict(SECURITY_HEADERS), "changes": {"X-A": "v"}},
  ], ids=["none", "empty", "another-header", "a-cors-header", "empty-name", "another-name-with-a-space", "a-null-default",
          "a-null-x", "blank", "a-number", "an-object", "the-default", "the-payload-echoed"])
  def test_what_holds_no_change_is_dropped(self, headers):
    assert validate_response_headers(headers) is None

  @pytest.mark.parametrize("name", ["Content-Security-Policy", "content-security-policy"])
  def test_a_null_csp_is_sent_by_the_application_itself(self, name):
    assert validate_response_headers({name: None, "Permissions-Policy": None}) == {"Content-Security-Policy": None}

  def test_a_dropped_header_leaves_the_others(self):
    assert validate_response_headers({"Set-Cookie": "a=b", "Referrer-Policy": None, "X-App": "v1",
                                      "X-Frame-Options": "SAMEORIGIN"}) == {"X-App": "v1", "X-Frame-Options": "SAMEORIGIN"}

  @pytest.mark.parametrize("headers, message", [
      (["X-A"], "must be an object"),
      ({"X-Bad Name": "v"}, "Invalid header name"),
      ({"X-A": "one\r\nSet-Cookie: a=b"}, "one line"),
      ({"X-A": "a\x00b"}, "one line"),
      ({"X-A": "{{nonce}}"}, "can't be sent"),
      ({"X-A": "hi \U0001f600"}, "can't be sent"),
      ({"Content-Security-Policy": "caf\u00e9"}, "can't be sent"),
      ({"X-A": "a\ud800"}, "can't be sent"),
      ({"Content-Security-Policy": "v" * 4097}, "one line"),
      ({"x-frame-options": "DENY", "X-Frame-Options": "SAMEORIGIN"}, "given twice"),
      ({"X-App": None, "x-app": "b"}, "given twice"),
      ({f"X-H{n}": "v" for n in range(MAX_RESPONSE_HEADERS + 1)}, "at most"),
  ], ids=["not-a-map", "an-x-name-with-a-space", "a-line-break", "a-nul", "a-template", "an-emoji", "an-accent",
          "half-a-character", "too-long", "a-default-twice", "an-x-twice",
          "too-many"])
  def test_a_header_sage_cannot_send_is_refused(self, headers, message):
    with pytest.raises(ValueError, match=message):
      validate_response_headers(headers)

  def test_as_many_headers_as_allowed_are_kept_past_dropped_ones(self):
    headers = {"Set-Cookie": "a=b", **{f"X-H{n}": "v" for n in range(MAX_RESPONSE_HEADERS)}}
    assert len(validate_response_headers(headers)) == MAX_RESPONSE_HEADERS

  def test_the_defaults_go_with_the_changes_over_them(self):
    sent = response_headers({"Content-Security-Policy": "default-src *", "X-App": "v1"})
    assert sent == {**SECURITY_HEADERS, "Content-Security-Policy": "default-src *", "X-App": "v1"}

  def test_a_header_the_application_sends_itself_is_left_out(self):
    sent = response_headers({"Content-Security-Policy": None, "X-App": "v1"})
    assert "Content-Security-Policy" not in sent and sent == {**{name: value for name, value in SECURITY_HEADERS.items()
                                                                 if name not in APPLICATION_OWN_HEADERS}, "X-App": "v1"}

  def test_without_changes_every_default_is_sent(self):
    assert response_headers(None) == SECURITY_HEADERS


class TestLimits:
  def test_no_limit_is_none(self):
    assert (validate_memory_limit(None), validate_cpu_limit(None)) == (None, None)

  @pytest.mark.parametrize("value", [6, 512, 65536])
  def test_a_memory_limit_of_at_least_6_mb_is_kept(self, value):
    assert validate_memory_limit(value) == value

  @pytest.mark.parametrize("value", [5, 0, -1, 512.0, "512", True])
  def test_any_other_memory_limit_is_refused(self, value):
    with pytest.raises(ValueError, match="whole number of MB, at least 6"):
      validate_memory_limit(value)

  @pytest.mark.parametrize("value, kept", [(0.1, 0.1), (0.5, 0.5), (2, 2.0), (1.26, 1.3), (0.06, 0.1)])
  def test_a_cpu_limit_is_kept_to_one_decimal(self, value, kept):
    assert validate_cpu_limit(value) == kept

  @pytest.mark.parametrize("value", [0, 0.04, -1, "1", True, float("nan"), float("inf")])
  def test_any_other_cpu_limit_is_refused(self, value):
    with pytest.raises(ValueError, match="number of CPUs, at least 0.1"):
      validate_cpu_limit(value)
