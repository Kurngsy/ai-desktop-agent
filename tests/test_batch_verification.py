import tempfile
import unittest
from unittest import mock

from desktop_agent import daemon as agent_daemon


class BatchVerificationTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.daemon = agent_daemon.AgentDaemon("127.0.0.1", 0, self.tempdir.name)

    def tearDown(self):
        self.tempdir.cleanup()

    def _run_batch(self, steps, responses=None, stop_on_error=True):
        responses = dict(responses or {})
        real_handle = self.daemon.handle
        calls = []

        def routed(request):
            if request["method"] == "observe":
                key = request.get("params", {}).get("key", "default")
                calls.append(key)
                return responses[key]
            calls.append(request["method"])
            return real_handle(request)

        with mock.patch.object(self.daemon, "handle", side_effect=routed):
            response = real_handle({
                "method": "batch",
                "params": {
                    "stop_on_error": stop_on_error,
                    "steps": steps,
                },
            })
        return response, calls

    def test_expectations_confirm_a_batch_only_when_the_final_step_passes(self):
        observation = {
            "ok": True,
            "readiness": {"outcome": "ready", "waited_ms": 310},
            "elements": [
                {"role": "Button", "name": "Cancel"},
                {"role": "Button", "name": "Save", "enabled": True},
            ],
            "status_text": "document_ready",
            "count": 3,
        }
        response, _calls = self._run_batch([{
            "method": "observe",
            "params": {"key": "final"},
            "expect": {
                "ok": True,
                "readiness.outcome": "ready",
                "readiness.timed_out": {"$exists": False},
                "readiness.waited_ms": {"$gte": 250, "$lt": 1000},
                "elements": {"$contains": {"role": "Button", "name": "Save"}},
                "status_text": {"$contains": "ready"},
                "count": {"$in": [1, 3]},
            },
        }], responses={"final": observation})

        self.assertTrue(response["ok"])
        self.assertEqual(response["failed_count"], 0)
        self.assertEqual(response["verification"]["status"], "confirmed")
        self.assertEqual(response["verification"]["confirmed_count"], 1)
        step = response["results"][0]
        self.assertEqual(step["verification"]["status"], "confirmed")
        self.assertTrue(all(check["passed"] for check in step["verification"]["checks"]))

    def test_unasserted_or_stale_confirmation_stays_unverified(self):
        response, _calls = self._run_batch([{
            "method": "observe",
            "params": {"key": "ready"},
            "expect": {"readiness.outcome": "ready"},
        }, {
            "method": "observe",
            "params": {"key": "later"},
        }], responses={
            "ready": {"ok": True, "readiness": {"outcome": "ready"}},
            "later": {"ok": True, "readiness": {"outcome": "loading"}},
        })

        self.assertTrue(response["ok"])
        self.assertEqual(
            [step["verification"]["status"] for step in response["results"]],
            ["confirmed", "unverified"],
        )
        self.assertEqual(response["verification"]["status"], "unverified")
        self.assertEqual(response["verification"]["last_step_status"], "unverified")

    def test_failed_expectation_aborts_before_the_next_step(self):
        response, calls = self._run_batch([{
            "method": "observe",
            "params": {"key": "loading"},
            "expect": {
                "readiness.outcome": "ready",
                "missing.path": {"$exists": True},
            },
        }, {
            "method": "observe",
            "params": {"key": "must_not_run"},
        }], responses={
            "loading": {"ok": True, "readiness": {"outcome": "loading"}},
            "must_not_run": {"ok": True},
        })

        self.assertFalse(response["ok"])
        self.assertTrue(response["aborted"])
        self.assertEqual(response["failed_count"], 1)
        self.assertEqual(calls, ["loading"])
        verification = response["results"][0]["verification"]
        self.assertEqual(verification["status"], "failed")
        checks = verification["checks"]
        self.assertEqual(checks[0]["actual"], "loading")
        self.assertEqual(checks[0]["reason"], "value_mismatch")
        self.assertEqual(checks[1]["actual"], {"missing": True})
        self.assertEqual(checks[1]["reason"], "existence_mismatch")
        self.assertEqual(response["verification"]["status"], "failed")

    def test_failed_expectation_can_continue_when_stop_on_error_is_false(self):
        response, calls = self._run_batch([
            {"method": "observe", "params": {"key": "bad"}, "expect": {"value": 2}},
            {"method": "observe", "params": {"key": "next"}, "expect": {"value": 3}},
        ], responses={
            "bad": {"ok": True, "value": 1},
            "next": {"ok": True, "value": 3},
        }, stop_on_error=False)

        self.assertTrue(response["ok"])
        self.assertFalse(response["aborted"])
        self.assertEqual(calls, ["bad", "next"])
        self.assertEqual(response["failed_count"], 1)
        self.assertEqual(response["verification"]["status"], "failed")
        self.assertEqual(response["verification"]["confirmed_count"], 1)
        self.assertEqual(response["verification"]["failed_count"], 1)

    def test_invalid_expectation_is_rejected_before_any_step_runs(self):
        real_handle = self.daemon.handle
        with mock.patch.object(self.daemon, "handle", wraps=real_handle) as routed:
            with self.assertRaises(agent_daemon.AgentRequestError) as caught:
                real_handle({
                    "method": "batch",
                    "params": {
                        "steps": [
                            {"method": "observe", "expect": {"ok": True}},
                            {
                                "method": "observe",
                                "expect": {"value": {"$in": 3}},
                            },
                        ],
                    },
                })

        self.assertEqual(caught.exception.kind, "invalid_expectation")
        self.assertEqual(caught.exception.details["step_index"], 1)
        self.assertEqual(caught.exception.details["operator"], "$in")
        self.assertEqual(routed.call_count, 0)

    def test_expectation_equality_keeps_booleans_distinct_from_numbers(self):
        response, _calls = self._run_batch([{
            "method": "observe",
            "params": {"key": "number"},
            "expect": {"value": True},
        }], responses={"number": {"ok": True, "value": 1}})

        self.assertTrue(response["aborted"])
        check = response["results"][0]["verification"]["checks"][0]
        self.assertFalse(check["passed"])
        self.assertEqual(check["expected"], True)
        self.assertEqual(check["actual"], 1)

    def test_verification_evidence_does_not_duplicate_large_images(self):
        large_image = "data:image/jpeg;base64," + ("A" * 5000)
        response, _calls = self._run_batch([{
            "method": "observe",
            "params": {"key": "snapshot"},
            "expect": {"image": {"$contains": "data:image/jpeg;base64,"}},
        }], responses={
            "snapshot": {"ok": True, "image": large_image},
        })

        self.assertEqual(response["verification"]["status"], "confirmed")
        evidence = response["results"][0]["verification"]["checks"][0]["actual"]
        self.assertTrue(evidence["truncated"])
        self.assertEqual(len(evidence["preview"]), 600)
        self.assertEqual(evidence["original_chars"], len(large_image) + 2)

    def test_failed_wait_condition_remains_a_semantic_failure_without_expect(self):
        with mock.patch.object(
            self.daemon,
            "wait_watch",
            return_value={"ok": True, "satisfied": False, "condition": "match"},
        ):
            response, _calls = self._run_batch([{
                "method": "wait_watch",
                "params": {"id": "watch-1", "condition": "match", "timeout": 0.01},
            }])

        self.assertFalse(response["ok"])
        self.assertTrue(response["aborted"])
        self.assertEqual(response["failed_count"], 1)
        verification = response["results"][0]["verification"]
        self.assertEqual(verification["status"], "failed")
        self.assertEqual(verification["reason"], "step_failed")


if __name__ == "__main__":
    unittest.main()
