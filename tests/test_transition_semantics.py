import tempfile
import unittest
from unittest import mock

import numpy as np

from desktop_agent import daemon as agent_daemon


class ReadyTransitionSemanticsTests(unittest.TestCase):
    def test_loading_like_frame_is_not_transition_evidence_without_visual_change(self):
        black = np.zeros((80, 120, 3), dtype=np.uint8)
        with tempfile.TemporaryDirectory() as tempdir:
            daemon = agent_daemon.AgentDaemon("127.0.0.1", 0, tempdir)
            reference = agent_daemon._readiness_sample(black)
            with mock.patch.object(
                daemon,
                "_copy_capture_region_locked",
                return_value=black.copy(),
            ):
                _frame, report = daemon._capture_ready_frame(
                    [0, 0, 120, 80],
                    1.0,
                    {
                        "poll_interval": 0.04,
                        "wait_timeout": 0.8,
                        "stable_loading_grace": 0.12,
                        "require_transition": True,
                    },
                    reference_sample=reference,
                )

        self.assertEqual(report["outcome"], "stable_loading_candidate")
        self.assertFalse(report["transition_observed"])
        self.assertFalse(report["ready"])


if __name__ == "__main__":
    unittest.main()
