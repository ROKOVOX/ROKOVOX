"""Verify the timing probes without PortAudio, disk writes or synthetic waits."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from .audio import AudioEngine, CueAudio
from .audio_trace import AudioTrace, TRACE_LIMIT


class AudioTraceTests(unittest.TestCase):
    def setUp(self):
        self.engine = AudioEngine(recording_seconds=0, trace_status=True, trace_timing=True)
        self.engine.set_origin(0)
        self.output = np.empty((480, 1), dtype=np.float32)
        self.time_info = SimpleNamespace(currentTime=0, outputBufferDacTime=0.02)

    def callback(self, start, wait=0, elapsed=1_000_000, underflow=False):
        with patch('live_e2e.audio.time.perf_counter_ns',
                   side_effect=(start, start + wait, start + elapsed)):
            self.engine._callback(self.output, 480, self.time_info,
                                  SimpleNamespace(output_underflow=underflow))
        return self.output[:, 0].copy()

    def test_empty_started_cue_is_distinct_from_idle_and_portaudio_underflow(self):
        cue = CueAudio(6)
        self.engine.enqueue('dialogue', cue)
        np.testing.assert_array_equal(self.callback(0), 0)
        self.engine.append('dialogue', cue, np.full(120, .25, dtype=np.float32))
        heard = self.callback(20_000_000)
        np.testing.assert_array_equal(heard[:120], .25)
        np.testing.assert_array_equal(heard[120:], 0)
        self.engine.append('dialogue', cue, np.full(480, .25, dtype=np.float32))
        self.engine.finish(cue)
        np.testing.assert_array_equal(self.callback(61_000_000, underflow=True), .25)

        report = self.engine.timing_report()
        self.assertEqual(report['starved_callbacks'], 1)
        self.assertEqual(report['starved_samples'], 360)
        self.assertEqual(report['underflows'], 1)
        self.assertEqual(self.engine.output_underflows, 1)
        rows = [dict(zip(report['callback_fields'], row)) for row in report['callbacks']]
        self.assertEqual(rows[1]['cues'], [[6, 120, 120, 360]])
        self.assertEqual(rows[2]['cues'], [[6, 480, 480, 0]])
        self.assertEqual(rows[2]['previous_output_cues'], (6,))
        self.assertEqual(rows[2]['interval_ns'], 41_000_000)
        self.assertTrue(rows[2]['late_interval'])

    def test_lock_wait_and_producer_hold_are_measured_separately(self):
        cue = CueAudio(3)
        self.engine.enqueue('dialogue', cue)
        with patch('live_e2e.audio.time.perf_counter_ns', side_effect=(0, 3_000_000, 7_000_000)):
            self.engine.append('dialogue', cue, np.full(720, .5, dtype=np.float32))
        self.callback(8_000_000, wait=3_000_000, elapsed=25_000_000)
        self.engine.fade_out(cue, 100)
        self.callback(34_000_000)

        report = self.engine.timing_report()
        self.assertEqual(report['appends'], [(3_000_000, 3, 3_000_000, 4_000_000, 720, 720, 720)])
        self.assertEqual(report['max_callback_wait_ns'], 3_000_000)
        self.assertEqual(report['max_execution_ns'], 25_000_000)
        self.assertEqual(report['over_budget'], 1)
        self.assertEqual(report['starved_samples'], 0)
        self.assertEqual(cue.trace_queued_samples, 0)

    def test_export_is_deferred_and_both_rings_remain_bounded(self):
        self.engine.stream = SimpleNamespace()
        self.assertIsNone(self.engine.timing_report())
        self.assertIsNone(AudioEngine(recording_seconds=0).timing_report())
        trace = AudioTrace()
        for i in range(TRACE_LIMIT + 10):
            start = i * 40_000_000
            trace.callback(start, start, start + 1, 20_000_000, 0, True, [])
            trace.producer(start, 1, 0, 3_000_000, 480, 480, 480)
        report = trace.report(0)
        self.assertEqual(len(report['callbacks']), TRACE_LIMIT)
        self.assertEqual(len(report['appends']), TRACE_LIMIT)
        self.assertEqual(report['expired_callback_records'], 10)
        self.assertEqual(report['expired_producer_records'], 10)
        self.assertEqual(report['underflows'], TRACE_LIMIT + 10)
