#!/usr/bin/python3
"""Regression tests for check_borgbackup (N1) and check_carp (N3)."""

import os
import pathlib
import stat
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
CHECK_BORGBACKUP = str(HERE / 'check_borgbackup')
CHECK_CARP = str(HERE / 'check_carp')


class TestCheckBorgbackup(unittest.TestCase):

  def _run(self, status_path, now_epoch=1764266400, extra_args=()):
    env = os.environ.copy()
    env['NOW_EPOCH'] = str(now_epoch)
    return subprocess.run(
        [CHECK_BORGBACKUP, '-s', str(status_path), *extra_args],
        capture_output=True, text=True, env=env, timeout=10,
    )

  def test_dev_null_is_critical_not_ok(self):
    proc = self._run('/dev/null')
    self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
    self.assertIn('CRITICAL', proc.stdout)

  def test_missing_time_end_is_critical(self):
    with tempfile.NamedTemporaryFile('w', delete=False) as fh:
      self.addCleanup(pathlib.Path(fh.name).unlink, missing_ok=True)
      fh.write('Archive name: server-2026\nDuration: 5.0 seconds\n')
    proc = self._run(fh.name)
    self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
    self.assertIn('Missing or empty', proc.stdout)

  def test_empty_time_end_is_critical(self):
    with tempfile.NamedTemporaryFile('w', delete=False) as fh:
      self.addCleanup(pathlib.Path(fh.name).unlink, missing_ok=True)
      fh.write('Time (end):    \n')
    proc = self._run(fh.name)
    self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
    self.assertIn('Missing or empty', proc.stdout)

  def test_unparseable_timestamp_is_unknown(self):
    with tempfile.NamedTemporaryFile('w', delete=False) as fh:
      self.addCleanup(pathlib.Path(fh.name).unlink, missing_ok=True)
      fh.write('Time (end): not-a-date\n')
    proc = self._run(fh.name)
    self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
    self.assertIn('UNKNOWN', proc.stdout)

  def test_future_timestamp_is_unknown(self):
    with tempfile.NamedTemporaryFile('w', delete=False) as fh:
      self.addCleanup(pathlib.Path(fh.name).unlink, missing_ok=True)
      fh.write('Time (end): 2026-11-27 20:00:00 UTC\n')
    # 2026-11-27 18:00:00 UTC
    proc = self._run(fh.name, now_epoch=1795802400 - 7200)
    self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
    self.assertIn('future', proc.stdout)

  def test_failed_backup_indicator_is_critical(self):
    with tempfile.NamedTemporaryFile('w', delete=False) as fh:
      self.addCleanup(pathlib.Path(fh.name).unlink, missing_ok=True)
      fh.write('Time (end): 2026-11-27 17:00:00 UTC\nterminating with error status, rc 2\n')
    proc = self._run(fh.name, now_epoch=1795802400)
    self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
    self.assertIn('failed backup', proc.stdout)

  def test_nonzero_exit_code_is_critical(self):
    with tempfile.NamedTemporaryFile('w', delete=False) as fh:
      self.addCleanup(pathlib.Path(fh.name).unlink, missing_ok=True)
      fh.write('Exit code: 2\nTime (end): 2026-11-27 17:00:00 UTC\n')
    proc = self._run(fh.name, now_epoch=1795802400)
    self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
    self.assertIn('non-zero exit status', proc.stdout)

  def test_valid_recent_backup_is_ok(self):
    with tempfile.NamedTemporaryFile('w', delete=False) as fh:
      self.addCleanup(pathlib.Path(fh.name).unlink, missing_ok=True)
      fh.write('Exit code: 0\nTime (end): 2026-11-27 17:00:00 UTC\n')
    # 1 hour later: 2026-11-27 18:00:00 UTC = 1795802400
    proc = self._run(fh.name, now_epoch=1795802400)
    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
    self.assertIn('BACKUP OK', proc.stdout)


class TestCheckCarp(unittest.TestCase):

  def _make_exec(self, tmp, name, content):
    p = pathlib.Path(tmp) / name
    p.write_text(content, encoding='utf-8')
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return str(p)

  def test_missing_process_is_unknown(self):
    with tempfile.TemporaryDirectory() as tmp:
      syslog = pathlib.Path(tmp) / 'syslog'
      syslog.write_text('', encoding='utf-8')
      pgrep = self._make_exec(tmp, 'pgrep', '#!/bin/bash\nexit 1\n')
      env = os.environ.copy()
      env.update({'SYSLOG_FILE': str(syslog), 'PGREP_BIN': pgrep, 'CARP_TIMEOUT': '1'})
      proc = subprocess.run([CHECK_CARP, 'eth0', '10.0.0.1'],
                            capture_output=True, text=True, env=env, timeout=5)
      self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
      self.assertIn('No ucarp process found', proc.stdout)

  def test_other_instance_master_is_ignored_and_times_out_unknown(self):
    with tempfile.TemporaryDirectory() as tmp:
      syslog = pathlib.Path(tmp) / 'syslog'
      syslog.write_text('', encoding='utf-8')
      pgrep = self._make_exec(tmp, 'pgrep', '#!/bin/bash\necho 4242\n')
      # Fake kill appends a MASTER log line from a DIFFERENT PID (9999)
      fake_kill = self._make_exec(
          tmp, 'kill',
          f'#!/bin/bash\necho "Nov 27 18:00:00 host ucarp[9999]: [INFO] MASTER on eth1" >> "{syslog}"\nexit 0\n',
      )
      env = os.environ.copy()
      env.update({
          'SYSLOG_FILE': str(syslog),
          'PGREP_BIN': pgrep,
          'KILL_BIN': fake_kill,
          'CARP_TIMEOUT': '1',
      })
      proc = subprocess.run([CHECK_CARP, 'eth0', '10.0.0.1'],
                            capture_output=True, text=True, env=env, timeout=5)
      self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
      self.assertIn('Timed out', proc.stdout)

  def test_matching_pid_master_is_ok(self):
    with tempfile.TemporaryDirectory() as tmp:
      syslog = pathlib.Path(tmp) / 'syslog'
      syslog.write_text('', encoding='utf-8')
      pgrep = self._make_exec(tmp, 'pgrep', '#!/bin/bash\necho 4242\n')
      fake_kill = self._make_exec(
          tmp, 'kill',
          f'#!/bin/bash\necho "Nov 27 18:00:00 host ucarp[4242]: [INFO] MASTER on eth0" >> "{syslog}"\nexit 0\n',
      )
      env = os.environ.copy()
      env.update({
          'SYSLOG_FILE': str(syslog),
          'PGREP_BIN': pgrep,
          'KILL_BIN': fake_kill,
          'CARP_TIMEOUT': '2',
      })
      proc = subprocess.run([CHECK_CARP, 'eth0', '10.0.0.1'],
                            capture_output=True, text=True, env=env, timeout=5)
      self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
      self.assertIn('CARP OK:', proc.stdout)

  def test_matching_pid_backup_is_warning(self):
    with tempfile.TemporaryDirectory() as tmp:
      syslog = pathlib.Path(tmp) / 'syslog'
      syslog.write_text('', encoding='utf-8')
      pgrep = self._make_exec(tmp, 'pgrep', '#!/bin/bash\necho 4242\n')
      fake_kill = self._make_exec(
          tmp, 'kill',
          f'#!/bin/bash\necho "Nov 27 18:00:00 host ucarp[4242]: [INFO] BACKUP on eth0" >> "{syslog}"\nexit 0\n',
      )
      env = os.environ.copy()
      env.update({
          'SYSLOG_FILE': str(syslog),
          'PGREP_BIN': pgrep,
          'KILL_BIN': fake_kill,
          'CARP_TIMEOUT': '2',
      })
      proc = subprocess.run([CHECK_CARP, 'eth0', '10.0.0.1'],
                            capture_output=True, text=True, env=env, timeout=5)
      self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
      self.assertIn('CARP WARNING:', proc.stdout)


if __name__ == '__main__':
  unittest.main()
