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
CHECK_FILE_AGE = str(HERE / 'check_file_age')
CHECK_LSYNCD = str(HERE / 'check_lsyncd')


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


class TestCheckFileAge(unittest.TestCase):

  def test_oversized_int64_thresholds_return_unknown(self):
    with tempfile.NamedTemporaryFile('w', delete=False) as fh:
      self.addCleanup(pathlib.Path(fh.name).unlink, missing_ok=True)
      fh.write('ok\n')
    for warn, crit in (
        ('999999999999999999999999', '999999999999999999999999'),
        ('10', '9223372036854775808'),
        ('9223372036854775808', '9223372036854775808'),
    ):
      proc = subprocess.run(
          [CHECK_FILE_AGE, '-f', fh.name, '-w', warn, '-c', crit],
          capture_output=True, text=True, timeout=5,
      )
      self.assertEqual(proc.returncode, 3, f'warn={warn} crit={crit}: {proc.stdout}{proc.stderr}')
      self.assertIn('UNKNOWN:', proc.stdout)
      self.assertNotIn('integer', proc.stderr.lower())

  def test_max_int64_threshold_is_accepted(self):
    with tempfile.NamedTemporaryFile('w', delete=False) as fh:
      self.addCleanup(pathlib.Path(fh.name).unlink, missing_ok=True)
      fh.write('ok\n')
    proc = subprocess.run(
        [CHECK_FILE_AGE, '-f', fh.name, '-w', '10', '-c', '9223372036854775807'],
        capture_output=True, text=True, timeout=5,
    )
    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
    self.assertIn('OK:', proc.stdout)


class TestCheckLsyncd(unittest.TestCase):

  def _make_exec(self, tmp, name, content):
    p = pathlib.Path(tmp) / name
    p.write_text(content, encoding='utf-8')
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return str(p)

  def test_find_partial_output_failure_returns_unknown(self):
    with tempfile.TemporaryDirectory() as tmp:
      tmp_path = pathlib.Path(tmp)
      src_dir = tmp_path / 'watched'
      src_dir.mkdir()
      conf = tmp_path / 'lsyncd.conf'
      conf.write_text(f'sync {{ default.rsync, source="{src_dir}" }}\n', encoding='utf-8')
      fake_bin = tmp_path / 'bin'
      fake_bin.mkdir()
      self._make_exec(fake_bin, 'pgrep', '#!/bin/bash\necho 1234\n')
      self._make_exec(fake_bin, 'sysctl', '#!/bin/bash\necho 8192\n')
      # Simulate partial find output followed by permission error (exit 1)
      self._make_exec(
          fake_bin, 'find',
          f'#!/bin/bash\necho "{src_dir}"\necho "find: permission denied" >&2\nexit 1\n',
      )
      env = os.environ.copy()
      env['PATH'] = f'{fake_bin}:{env.get("PATH", "")}'
      env['LSYNCD_CONF_FILE'] = str(conf)
      proc = subprocess.run(
          [CHECK_LSYNCD],
          capture_output=True, text=True, env=env, timeout=5,
      )
      self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
      self.assertIn('LSYNCD UNKNOWN:', proc.stdout)


if __name__ == '__main__':
  unittest.main()
