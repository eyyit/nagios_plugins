"""Fixture tests: never interrupt cameras or modify recordings."""
import copy
import importlib.machinery
import importlib.util
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

loader = importlib.machinery.SourceFileLoader('check_frigate', str(pathlib.Path(__file__).with_name('check_frigate')))
spec = importlib.util.spec_from_loader(loader.name, loader)
check = importlib.util.module_from_spec(spec)
loader.exec_module(check)


class FrigateChecks(unittest.TestCase):
    def test_quality_thresholds_and_recovery(self):
        for statuses, expected in ((['ok','ok','ok'],0), (['bad','ok','ok'],0),
                                   (['bad','bad','ok'],0), (['bad','bad','bad'],2),
                                   (['timeout','ok','ok'],3)):
            with self.subTest(statuses=statuses):
                samples=[{'end':990-i*30,'status':status} for i,status in enumerate(statuses)]
                self.assertEqual(check.evaluate_quality(samples,1000)[0],expected)

    def test_quality_needs_spaced_recent_samples(self):
        for ends in ([990,989,988],[990,960],[800,770,740]):
            samples=[{'end':end,'status':'bad'} for end in ends]
            self.assertEqual(check.evaluate_quality(samples,1000)[0],0)

    def test_quality_integrates_with_recording_and_cannot_hide_outage(self):
        self.camera['quality']=[{'end':990-i*30,'status':'bad'} for i in range(3)]
        code,text=check.evaluate_camera(self.camera,600,120,300)
        self.assertEqual(code,2)
        self.assertIn('quality_bad=3/3',text)
        self.camera['quality'][0]['status']='ok'
        self.assertEqual(check.evaluate_camera(self.camera,600,120,300)[0],0)
        self.camera['quality']=[{'end':990,'status':'timeout'}]
        self.camera['recording_end']=0
        self.assertEqual(check.evaluate_camera(self.camera,600,120,300)[0],2)

    def test_quality_rejects_unknown_status(self):
        with self.assertRaises(ValueError):
            check.evaluate_quality([{'end':990,'status':'secret'}],1000)

    def setUp(self):
        self.camera = {'camera_config': {'enabled': True, 'record_enabled': True}, 'stats': {'camera_fps': 5, 'process_fps': 5}, 'recording_end': 980, 'now': 1000, 'file_exists': True, 'recording_intervals': [[900, 980]], 'missing_recent_files': 0}

    def test_camera_states(self):
        for age, expected in ((20, 0), (120, 0), (121, 2), (300, 2), (301, 2)):
            with self.subTest(age=age):
                self.camera['recording_end'] = 1000 - age
                self.assertEqual(check.evaluate_camera(self.camera, 600, 120, 300)[0], expected)

    def test_quiet_freshness_threshold_and_persistent_outage(self):
        for age, expected in ((599, 0), (600, 0), (601, 2), (899, 2), (900, 2)):
            with self.subTest(age=age):
                self.camera['recording_end'] = 1000 - age
                self.assertEqual(check.evaluate_camera(self.camera, 600, 600, 900)[0], expected)

    def test_low_fps(self):
        self.camera['stats']['process_fps'] = 0
        self.camera['stats']['camera_fps'] = 0
        self.assertEqual(check.evaluate_camera(self.camera, 600, 120, 300)[0], 0)
        del self.camera['stats']
        self.assertEqual(check.evaluate_camera(self.camera, 600, 120, 300)[0], 0)

    def test_single_recovered_gap_is_informational_then_expires(self):
        self.camera['recording_intervals'] = [[800, 850], [900, 980]]
        code, text = check.evaluate_camera(self.camera, 600, 120, 300)
        self.assertEqual(code, 0)
        self.assertIn('(50s)', text)
        self.assertIn('1970-01-01T00:14:10+00:00', text)
        self.camera.update(now=1801, recording_end=1800,
                           recording_intervals=[[900, 980], [980, 1800]])
        self.assertEqual(check.evaluate_camera(self.camera, 2000, 120, 300)[0], 0)

    def test_overlap_and_gap_boundaries(self):
        self.assertEqual(check.recording_gaps([[900, 950], [910, 920], [940, 980]], 1000), [])
        self.assertEqual(check.recording_gaps([[800, 850], [879.9, 980]], 1000), [])
        self.assertEqual(check.recording_gaps([[800, 850], [880, 980]], 1000), [(850, 880)])
        self.assertEqual(check.recording_gaps([[0, 50], [140, 980]], 1000), [(100, 140)])
        self.assertEqual(check.recording_gaps([[0, 50], [120, 980]], 1000), [])
        self.assertEqual(check.recording_gaps([[0, 1000]], 1100), [])

    def test_missing_recent_file_is_critical(self):
        self.camera['missing_recent_files'] = 1
        self.assertEqual(check.evaluate_camera(self.camera, 600, 120, 300)[0], 2)

    def test_missing_and_disabled_camera(self):
        for config in (None, {'enabled': False, 'record_enabled': True}, {'enabled': True, 'record_enabled': False}):
            self.camera['camera_config'] = config
            self.assertEqual(check.evaluate_camera(self.camera, 600, 120, 300)[0], 2)

    def test_no_file_and_no_recordings(self):
        self.camera['file_exists'] = False
        self.assertEqual(check.evaluate_camera(self.camera, 600, 120, 300)[0], 2)
        self.camera['recording_end'] = None
        self.assertEqual(check.evaluate_camera(self.camera, 600, 120, 300)[0], 2)

    def test_startup_grace(self):
        self.camera['recording_end'] = None
        self.assertEqual(check.evaluate_camera(self.camera, 100, 120, 300)[0], 0)

    def test_memory_thresholds_and_historical_counters(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = pathlib.Path(directory) / 'state.json'
            data = self.memory_fixture()
            data['stat'].update(file=100, inactive_file=100)
            data.update(swap=7)
            data['events'].update(max=42, oom=1, oom_kill=1)
            for usage, code in ((840, 0), (850, 1), (950, 2)):
                data['current'] = usage + 100
                result = check.evaluate_memory(
                    data, 85, 95, state_path=state_path
                )
                self.assertEqual(result[0], code)
                self.assertIn('memory_cache=100B', result[1])
                self.assertIn(f'memory_noncache={usage}B', result[1])
                self.assertIn('memory_swap=7B', result[1])

    def test_memory_cache_shmem_slab_and_pressure_thresholds(self):
        unit = 2**20
        data = {
            'current': 1200 * unit,
            'limit': 1000 * unit,
            'stat': {
                'file': 500 * unit,
                'shmem': 100 * unit,
                'slab_reclaimable': 100 * unit,
                'inactive_file': 50 * unit,
            },
            'swap': 12 * unit,
            'pressure': {'full_avg300': 1.0},
            'events': {'max': 0, 'oom': 0, 'oom_kill': 0},
        }
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / 'state.json'
            code, message = check.evaluate_memory(data, 85, 95, state_path=path)
        self.assertEqual(code, 1)
        self.assertIn('noncache_RAM=700MiB (70.0%)', message)
        self.assertIn('file_cache=400MiB', message)
        self.assertIn('swap=12MiB', message)
        self.assertIn('recent_oom=no', message)
        self.assertIn(f'memory_noncache={700 * unit}B', message)
        self.assertIn(f'memory_cache={400 * unit}B', message)
        self.assertIn(f'memory_swap={12 * unit}B', message)
        self.assertIn('memory_full_pressure=1.00%', message)
        self.assertIn(f'memory_working_set={1150 * unit}B', message)
        data['pressure']['full_avg300'] = 5
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / 'state'
            self.assertEqual(
                check.evaluate_memory(data, 85, 95, state_path=path)[0], 2
            )

    def test_memory_pressure_requires_finite_percentages(self):
        data = self.memory_fixture()
        data['pressure']['full_avg300'] = float('nan')
        with self.assertRaises(ValueError):
            check.evaluate_memory(data, 85, 95)

    def test_memory_diagnostic_reads_cgroup_swap_and_full_pressure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            files = {
                'memory.current': '1234',
                'memory.max': '4096',
                'memory.swap.current': '77',
                'memory.stat': 'file 900\nshmem 100\n'
                'slab_reclaimable 80\ninactive_file 700\n',
                'memory.events': 'max 4\noom 2\noom_kill 1\n',
                'memory.pressure': 'some avg10=0.00 avg60=0.00 '
                'avg300=0.00 total=0\n'
                'full avg10=0.50 avg60=0.25 '
                'avg300=1.25 total=9000\n',
            }
            for name, contents in files.items():
                (root / name).write_text(contents)
            diagnostic = check.DIAGNOSTIC.replace(
                "pathlib.Path('/sys/fs/cgroup')", f'pathlib.Path({str(root)!r})'
            )
            result = subprocess.run(
                [sys.executable, '-c', diagnostic, 'memory', ''],
                capture_output=True,
                text=True,
                check=True,
            )
            data = json.loads(result.stdout)
            self.assertEqual(data['swap'], 77)
            self.assertEqual(data['pressure']['full_avg300'], 1.25)
            (root / 'memory.pressure').write_text(
                'full avg10=nan avg60=0 avg300=0 total=0\n'
            )
            failed = subprocess.run(
                [sys.executable, '-c', diagnostic, 'memory', ''],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(failed.returncode, 0)

    def test_oom_latch_tracks_same_container_and_expires(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = pathlib.Path(directory) / 'state.json'
            data = self.memory_fixture()
            data['events'].update(oom=2, oom_kill=3)

            def evaluate(
                now, started='2026-11-04T00:00:00+00:00', path=state_path
            ):
                return check.evaluate_memory(data, 85, 95, started, path, now)

            self.assertEqual(evaluate(1000)[0], 0)
            data['events']['oom_kill'] = 4
            code, message = evaluate(1001)
            self.assertEqual(code, 2)
            self.assertIn('recent_oom=yes', message)
            self.assertEqual(evaluate(1899)[0], 2)
            self.assertEqual(evaluate(1901)[0], 0)
            restart_path = pathlib.Path(directory) / 'restart.json'
            self.assertEqual(evaluate(1000, path=restart_path)[0], 0)
            data['events']['oom_kill'] += 1
            self.assertEqual(evaluate(1001, path=restart_path)[0], 2)
            self.assertEqual(
                evaluate(1002, '2026-11-05T00:00:00+00:00', restart_path)[0], 0
            )

    def test_invalid_oom_state_is_unknown_unless_memory_is_critical(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = pathlib.Path(directory) / 'state.json'
            state_path.write_text('{broken')
            data = self.memory_fixture()
            with self.assertRaises(ValueError):
                check.evaluate_memory(
                    data, 85, 95, '2026-11-04T00:00:00+00:00', state_path, 1000
                )
            data['current'] = 1000
            self.assertEqual(
                check.evaluate_memory(
                    data, 85, 95, '2026-11-04T00:00:00+00:00', state_path, 1000
                )[0],
                2,
            )

    def test_state_replacement_preserves_owner_and_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / 'state.json'
            data = self.memory_fixture()
            check.evaluate_memory(data, 85, 95, state_path=path, now=1000)
            path.chmod(0o640)
            before = path.stat()
            check.evaluate_memory(data, 85, 95, state_path=path, now=1001)
            after = path.stat()
            self.assertEqual(
                (after.st_uid, after.st_mode), (before.st_uid, before.st_mode)
            )

    def test_memory_state_lock_does_not_wait(self):
        import fcntl

        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / 'state.json'
            lock_path = path.with_name(path.name + '.lock')
            data = self.memory_fixture()
            with lock_path.open('w') as lock_file:
                fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with self.assertRaises(BlockingIOError):
                    check.memory_state(
                        data, '2026-11-04T00:00:00+00:00', path, 1000
                    )
            self.assertEqual(
                check.evaluate_memory(data, 85, 95, state_path=path, now=1000)[
                    0
                ],
                0,
            )

    def test_state_chmod_race_does_not_touch_symlink_target(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / 'state.json'
            victim = path.with_name('victim')
            data = self.memory_fixture()
            check.evaluate_memory(data, 85, 95, state_path=path, now=1000)
            path.chmod(0o640)
            victim.write_text('safe')
            victim.chmod(0o600)
            chmod = check.os.chmod

            def attack(name, mode):
                pathlib.Path(name).unlink()
                pathlib.Path(name).symlink_to(victim)
                chmod(name, mode)

            with mock.patch.object(check.os, 'chmod', side_effect=attack):
                check.evaluate_memory(data, 85, 95, state_path=path, now=1001)
            self.assertEqual(victim.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.stat().st_mode & 0o777, 0o640)
            self.assertFalse(path.is_symlink())

    def test_memory_cli_state_failure_is_unknown_or_preserves_critical(self):
        started = '2026-11-04T00:00:00+00:00'
        info = json.dumps({'Running': True, 'StartedAt': started})
        for current, expected in ((100, 3), (1000, 2)):
            data = self.memory_fixture()
            data['current'] = current
            with (
                mock.patch.object(
                    check, 'execute', side_effect=[info, json.dumps(data)]
                ),
                mock.patch.object(check, 'memory_state', side_effect=OSError()),
                mock.patch('builtins.print'),
            ):
                self.assertEqual(check.main(['memory']), expected)

    def test_invalid_memory_threshold_cli_is_unknown(self):
        info = json.dumps(
            {'Running': True, 'StartedAt': '2026-11-04T00:00:00+00:00'}
        )
        data = json.dumps(self.memory_fixture())
        with (
            mock.patch.object(check, 'execute', side_effect=[info, data]),
            mock.patch('builtins.print'),
        ):
            self.assertEqual(
                check.main(['memory', '--warning', '95', '--critical', '85']), 3
            )

    def memory_fixture(self):
        return {
            'current': 100,
            'limit': 1000,
            'stat': {
                'file': 0,
                'shmem': 0,
                'slab_reclaimable': 0,
                'inactive_file': 0,
            },
            'swap': 0,
            'pressure': {'full_avg300': 0.0},
            'events': {'max': 0, 'oom': 0, 'oom_kill': 0},
        }

    def test_invalid_memory(self):
        with self.assertRaises(ValueError):
            check.evaluate_memory({'current': 1, 'limit': 0}, 85, 95)

    def test_unknown_timeout_permission_and_bad_json(self):
        for error in (subprocess.TimeoutExpired(['docker'], 20), subprocess.CalledProcessError(1, ['docker']), FileNotFoundError()):
            with mock.patch.object(check, 'execute', side_effect=error), mock.patch('builtins.print'):
                self.assertEqual(check.main(['memory']), 3)
        with mock.patch.object(check, 'execute', return_value='invalid'), mock.patch('builtins.print'):
            self.assertEqual(check.main(['memory']), 3)

    def test_unknown_unsupported_schema_and_api_failure(self):
        state = '{"Running":true,"StartedAt":"2020-01-01T00:00:00Z"}'
        for diagnostic in ('{}', '{"camera_config":null}'):
            with mock.patch.object(check, 'execute', side_effect=[state, diagnostic]), mock.patch('builtins.print'):
                self.assertEqual(check.main(['memory']), 3)
        with mock.patch.object(check, 'execute', side_effect=[state, subprocess.CalledProcessError(1, ['docker'])]), mock.patch('builtins.print'):
            self.assertEqual(check.main(['camera', 'Doorbell']), 3)

    def test_nonfinite_recording_rejected(self):
        self.camera['recording_intervals'] = [[900, float('nan')]]
        with self.assertRaises(ValueError):
            check.evaluate_camera(self.camera, 600, 120, 300)


class AlertPolicyTests(unittest.TestCase):
    def test_hourly_gap_count_and_loss_budgets(self):
        data = dict(camera_config=dict(enabled=True, record_enabled=True), now=4000,
                    recording_end=3990, file_exists=True, missing_recent_files=0,
                    recording_intervals=[[1000,1100],[1130,2000],[2030,3000],[3030,3990]])
        self.assertEqual(check.evaluate_camera(data,600,600,900)[0],0)
        data['recording_intervals']=[[1000,1100],[1279,3990]]
        self.assertEqual(check.evaluate_camera(data,600,600,900)[0],0)
        data['recording_intervals']=[[1000,1100],[1280,3990]]
        self.assertEqual(check.evaluate_camera(data,600,600,900)[0],0)
        data['recording_intervals']=[[0,100],[1000,3990]]
        self.assertEqual(check.evaluate_camera(data,600,600,900)[0],0)
        data.update(now=8000,recording_end=7990,recording_intervals=[[0,100],[1000,7990]])
        self.assertEqual(check.evaluate_camera(data,600,600,900)[0],0)

    def test_cleaner_new_recording_resets_corruption_incident(self):
        samples = [dict(end=990, status='ok'), dict(end=960, status='bad'),
                   dict(end=930, status='bad')]
        self.assertEqual(check.evaluate_quality(samples, 1000)[0], 0)
        samples = [dict(end=990, status='bad'), dict(end=960, status='bad'),
                   dict(end=930, status='bad')]
        self.assertEqual(check.evaluate_quality(samples, 1000)[0], 2)

    def test_timing_fault_is_not_audio_corruption(self):
        namespace={}
        exec(check.AUDIO_CLASSIFIER+check.AUDIO_DETAILS,namespace)
        classify=namespace['audio_details']
        self.assertEqual(classify([dict(codec_type='video',start_time='0',duration='5.1'),
                                   dict(codec_type='audio',start_time='0.045',duration='15.9')]),('ok','bad'))
        self.assertEqual(classify([dict(codec_type='video',start_time='0',duration='10'),
                                   dict(codec_type='audio',start_time='0',duration='0.021')]),('bad','ok'))
        self.assertEqual(classify([dict(codec_type='video',start_time='0',duration='10'),
                                   dict(codec_type='audio',start_time='43893',duration='10')]),('ok','bad'))

    def test_sustained_timing_fault_still_alerts(self):
        data=dict(camera_config=dict(enabled=True,record_enabled=True),now=1000,
                  recording_end=990,file_exists=True,missing_recent_files=0,
                  recording_intervals=[[900,990]],audio_expected=True,
                  timing_quality=[dict(end=990-i*30,status='bad') for i in range(3)])
        code,message=check.evaluate_camera(data,600,120,300)
        self.assertEqual(code,2)
        self.assertIn('av_timing_bad=3/3',message)


class AudioClassifierTests(unittest.TestCase):
    def setUp(self):
        namespace = {}
        exec(check.AUDIO_CLASSIFIER, namespace)
        self.classify = namespace['audio_status']
        self.streams = [dict(codec_type='video', start_time='0', duration='10'),
                        dict(codec_type='audio', start_time='0.02', duration='10')]

    def test_aligned_audio_and_silence_are_healthy(self):
        self.assertEqual(self.classify(self.streams), 'ok')
        self.streams[1]['start_time'] = '-0.02'
        self.assertEqual(self.classify(self.streams), 'ok')

    def test_observed_garage_offset_is_bad(self):
        self.streams[1].update(start_time='43893.710000', duration='0.031104')
        self.assertEqual(self.classify(self.streams), 'bad')

    def test_missing_audio_and_truncated_audio_are_bad(self):
        self.assertEqual(self.classify(self.streams[:1]), 'bad')
        self.streams[1]['duration'] = '0.03'
        self.assertEqual(self.classify(self.streams), 'bad')

    def test_skew_boundary_and_excessive_tail(self):
        self.streams[1].update(start_time='2', duration='8')
        self.assertEqual(self.classify(self.streams), 'ok')
        self.streams[1]['start_time'] = '2.001'
        self.assertEqual(self.classify(self.streams), 'bad')
        self.streams[1].update(start_time='0', duration='13')
        self.assertEqual(self.classify(self.streams), 'bad')

    def test_invalid_metadata_is_unknown_not_healthy(self):
        for value in ('N/A', 'nan', 'inf', None):
            self.streams[1]['duration'] = value
            self.assertEqual(self.classify(self.streams), 'unavailable')

    def test_audio_failures_reach_camera_check(self):
        data = dict(camera_config=dict(enabled=True, record_enabled=True), now=1000,
                    recording_end=990, file_exists=True, recording_intervals=[[900,990]],
                    missing_recent_files=0, quality=[], audio_expected=True)
        for statuses, expected in ((['bad','bad','bad'],2), (['bad','bad','ok'],0),
                                   (['ok','ok','ok'],0), (['timeout','ok','ok'],3)):
            data['audio_quality'] = [dict(end=990-i*30, status=s) for i,s in enumerate(statuses)]
            code, message = check.evaluate_camera(data, 600, 120, 300)
            self.assertEqual(code, expected)
            self.assertIn('audio_bad=', message)
        data['audio_expected'] = False
        self.assertEqual(check.evaluate_camera(data, 600, 120, 300)[0], 0)
        data['quality'] = [dict(end=990, status='timeout')]
        self.assertEqual(check.evaluate_camera(data, 600, 120, 300)[0], 3)
        data.update(recording_end=500, audio_expected=True)
        self.assertEqual(check.evaluate_camera(data, 600, 120, 300)[0], 2)


class QualityClassifierTests(unittest.TestCase):
    def test_timestamp_only_requires_successful_decode(self):
        namespace = {}
        exec(check.QUALITY_CLASSIFIER, namespace)
        classify = namespace['quality_status']
        warning = '[null @ 0x624243347000] Application provided invalid, non monotonically increasing dts to muxer in stream 0: 244 >= 244'
        self.assertEqual(classify(0, warning, 300), 'ok')
        self.assertEqual(classify(0, warning+'\n    Last message repeated 3 times', 300), 'ok')
        self.assertEqual(classify(0, '', 300), 'ok')
        for code, text, frames in ((1, warning, 300), (0, warning, 0),
                                   (0, warning+'\n[h264 @ 0xabc] no frame!', 300),
                                   (0, 'unknown diagnostic', 300),
                                   (0, 'Last message repeated 3 times', 300),
                                   (0, warning+'\n[h264 @ 0xabc] no frame!\nLast message repeated 3 times', 300)):
            self.assertEqual(classify(code, text, frames), 'bad')


if __name__ == '__main__':
    unittest.main()
