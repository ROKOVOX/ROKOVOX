"""Windows FFmpeg helpers keep pipes/logs without showing a console."""

import subprocess
import unittest
from unittest.mock import patch

from live_e2e.video_source import NO_WINDOW, directshow_video_devices


class WindowedSubprocessTests(unittest.TestCase):
    def test_device_probe_has_no_console_and_keeps_stderr(self):
        self.assertEqual(NO_WINDOW, subprocess.CREATE_NO_WINDOW)
        result = subprocess.CompletedProcess([], 1, "", '[dshow @ x] "USB3 Video" (video)\n')
        with patch("live_e2e.video_source.subprocess.run", return_value=result) as run:
            self.assertEqual(directshow_video_devices(), ["USB3 Video"])
            self.assertEqual(run.call_args.kwargs["creationflags"], NO_WINDOW)
            self.assertTrue(run.call_args.kwargs["capture_output"])

    def test_device_probe_accepts_both_directshow_log_formats(self):
        # Captured DirectShow lines from Gyan 7.1 and FFmpeg 9.1.
        for prefix in ("[dshow @ 0000019b2710fdc0]", "[in#0 @ 0000029105190ac0]"):
            with self.subTest(prefix=prefix):
                stderr = (
                    f'{prefix} "Integrated Camera" (none)\n'
                    f'{prefix}   Alternative name "device-path"\n'
                    f'{prefix} "OBS Virtual Camera" (video)\n'
                    f'{prefix} "Test microphone" (audio)\n'
                    '[other @ 123] "Unrelated device" (video)\n'
                    'Error opening input file dummy.\n'
                )
                result = subprocess.CompletedProcess([], 1, "", stderr)
                with patch("live_e2e.video_source.subprocess.run", return_value=result):
                    self.assertEqual(directshow_video_devices(),
                                     ["Integrated Camera", "OBS Virtual Camera"])


if __name__ == "__main__":
    unittest.main()
