#!/usr/bin/python3
"""Unit tests for check_docker restart-loop detection and failure handling."""

from datetime import datetime, timezone
import os
import stat
import subprocess
import tempfile
import unittest

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'check_docker')
BASE_STARTED_AT = '2026-11-27T18:00:00Z'
BASE_EPOCH = int(datetime(2026, 11, 27, 18, 0, 0, tzinfo=timezone.utc).timestamp())


def _make_fake_docker(tmp_dir, *, ps_rc=0, exists=True, inspect_rc=None,
                      inspect_raw=None, running='true', restarting='false',
                      restart_count='0', health='healthy',
                      started_at='2026-11-27T18:00:00Z', ip='172.18.0.5'):
  """Create an executable fake docker CLI for testing check_docker."""
  path = os.path.join(tmp_dir, 'fake_docker')
  if inspect_rc is None:
    inspect_rc = 0 if exists else 1
  if inspect_raw is None:
    if inspect_rc == 0:
      inspect_out = f"{running}|{restarting}|{restart_count}|{started_at}|{health}|{ip}|{ip},"
    elif inspect_rc == 1 and not exists:
      inspect_out = "Error: No such object: nginx"
    else:
      inspect_out = "Error: daemon failure"
  else:
    inspect_out = inspect_raw

  body = f"""#!/bin/bash
if [ "$1" = "ps" ]; then
  if [ "$2" = "-q" ]; then
    printf "c1\\nc2\\n"
  fi
  exit {ps_rc}
fi
if [ "$1" = "images" ]; then
  printf "i1\\n"
  exit 0
fi
if [ "$1" = "inspect" ]; then
  printf '%s\\n' {inspect_out!r}
  exit {inspect_rc}
fi
exit 0
"""
  with open(path, 'w', encoding='utf-8') as fh:
    fh.write(body)
  os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
  return path


class TestCheckDocker(unittest.TestCase):

  def _run(self, fake_docker, container='nginx', now_epoch=BASE_EPOCH + 20):
    env = os.environ.copy()
    env['DOCKER'] = fake_docker
    env['NOW_EPOCH'] = str(now_epoch)
    return subprocess.run(
        [SCRIPT, container],
        capture_output=True, text=True, env=env, timeout=10,
    )

  def test_single_recent_restart_is_ok(self):
    with tempfile.TemporaryDirectory() as tmp:
      fake = _make_fake_docker(
          tmp, restart_count='0', started_at=BASE_STARTED_AT)
      proc = self._run(fake, now_epoch=BASE_EPOCH + 20)
      self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
      self.assertIn('NGINX OK: Container is running and healthy', proc.stdout)
      self.assertIn('RestartCount: 0', proc.stdout)

  def test_one_or_two_crashes_below_loop_threshold_is_ok(self):
    with tempfile.TemporaryDirectory() as tmp:
      fake = _make_fake_docker(
          tmp, restart_count='2', started_at=BASE_STARTED_AT)
      proc = self._run(fake, now_epoch=BASE_EPOCH + 20)
      self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
      self.assertIn('NGINX OK', proc.stdout)

  def test_restart_loop_detected_while_running_recently(self):
    with tempfile.TemporaryDirectory() as tmp:
      fake = _make_fake_docker(
          tmp, restart_count='3', started_at=BASE_STARTED_AT,
          health='starting')
      proc = self._run(fake, now_epoch=BASE_EPOCH + 20)
      self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
      self.assertIn('CRITICAL: Container is in a restart loop', proc.stdout)
      self.assertIn('RestartCount=3', proc.stdout)

  def test_restart_loop_detected_while_status_restarting(self):
    with tempfile.TemporaryDirectory() as tmp:
      fake = _make_fake_docker(
          tmp, restarting='true', restart_count='4')
      proc = self._run(fake, now_epoch=BASE_EPOCH + 20)
      self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
      self.assertIn('CRITICAL: Container is in a restart loop', proc.stdout)
      self.assertIn('status=restarting', proc.stdout)

  def test_old_restart_count_recovers_after_window(self):
    with tempfile.TemporaryDirectory() as tmp:
      fake = _make_fake_docker(
          tmp, restart_count='5', started_at=BASE_STARTED_AT)
      proc = self._run(fake, now_epoch=BASE_EPOCH + 1000)
      self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
      self.assertIn('NGINX OK', proc.stdout)
      self.assertIn('RestartCount: 5', proc.stdout)

  def test_stopped_container_warns(self):
    with tempfile.TemporaryDirectory() as tmp:
      fake = _make_fake_docker(tmp, running='false')
      proc = self._run(fake)
      self.assertEqual(proc.returncode, 1)
      self.assertIn('WARNING: Container is not running', proc.stdout)

  def test_unhealthy_container_warns(self):
    with tempfile.TemporaryDirectory() as tmp:
      fake = _make_fake_docker(tmp, health='unhealthy')
      proc = self._run(fake)
      self.assertEqual(proc.returncode, 1)
      self.assertIn('WARNING: Container is unhealthy', proc.stdout)

  def test_missing_container_is_critical(self):
    with tempfile.TemporaryDirectory() as tmp:
      fake = _make_fake_docker(tmp, exists=False)
      proc = self._run(fake)
      self.assertEqual(proc.returncode, 2)
      self.assertIn('CRITICAL: Container does not exist', proc.stdout)

  def test_inspect_exit_125_is_unknown_not_ok(self):
    with tempfile.TemporaryDirectory() as tmp:
      fake = _make_fake_docker(tmp, inspect_rc=125, inspect_raw='permission denied')
      proc = self._run(fake)
      self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
      self.assertIn('UNKNOWN: Docker inspect failed (exit 125)', proc.stdout)

  def test_inspect_timeout_is_unknown(self):
    with tempfile.TemporaryDirectory() as tmp:
      fake = _make_fake_docker(tmp, inspect_rc=124, inspect_raw='')
      proc = self._run(fake)
      self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
      self.assertIn('UNKNOWN: Docker inspect timed out', proc.stdout)

  def test_inspect_invalid_schema_is_unknown(self):
    with tempfile.TemporaryDirectory() as tmp:
      fake = _make_fake_docker(tmp, inspect_rc=0, inspect_raw='malformed-output')
      proc = self._run(fake)
      self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
      self.assertIn('UNKNOWN: Invalid docker inspect schema', proc.stdout)

  def test_inspect_invalid_running_bool_is_unknown(self):
    with tempfile.TemporaryDirectory() as tmp:
      fake = _make_fake_docker(tmp, running='maybe')
      proc = self._run(fake)
      self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
      self.assertIn('UNKNOWN: Invalid docker inspect State.Running', proc.stdout)

  def test_no_healthcheck_container_is_ok(self):
    with tempfile.TemporaryDirectory() as tmp:
      fake = _make_fake_docker(tmp, health='')
      proc = self._run(fake)
      self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
      self.assertIn('healthchecks are not implemented', proc.stdout)


if __name__ == '__main__':
  unittest.main()
