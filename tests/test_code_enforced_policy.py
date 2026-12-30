import tempfile
import unittest
from unittest import mock

from desktop_agent import daemon as agent_daemon


class CodeEnforcedPolicyTests(unittest.TestCase):
    def setUp(self):
        self.runtime = tempfile.TemporaryDirectory()
        self.addCleanup(self.runtime.cleanup)
        self.daemon = agent_daemon.AgentDaemon(
            "127.0.0.1", 0, self.runtime.name
        )
        self.daemon.configure_context({"enabled": False})
        self.addCleanup(self.daemon.close)

    def test_single_rpc_action_runs_inside_automatic_stage_lifecycle(self):
        order = []
        stage_params = {}

        def enter_stage(params):
            order.append("execution_stage")
            stage_params["entered"] = dict(params)
            return {"ok": True, "mode": "split"}

        def leave_stage(params):
            order.append("thinking_stage")
            stage_params["thinking"] = dict(params)
            return {"ok": True, "mode": "split"}

        def move(*_args, **_kwargs):
            order.append("move")
            return {
                "start_position": [0, 0],
                "target_position": [30, 40],
                "end_position": [30, 40],
                "external_pointer_interference": False,
                "pointer_on_target": True,
            }

        with mock.patch.object(
            self.daemon, "execution_stage", side_effect=enter_stage
        ), mock.patch.object(
            self.daemon, "thinking_stage", side_effect=leave_stage
        ), mock.patch.object(
            agent_daemon, "instrumented_move_to", side_effect=move
        ), mock.patch.object(
            agent_daemon.BASE, "cursor_position", return_value=(30, 40)
        ):
            result = self.daemon.handle({
                "method": "action",
                "params": {
                    "op": "move",
                    "x": 30,
                    "y": 40,
                    "duration": 0.1,
                    "wait": True,
                    "wait_ms": 2000,
                    "allow_foreground_takeover": True,
                },
            })

        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "done")
        self.assertEqual(order, ["execution_stage", "move", "thinking_stage"])
        self.assertTrue(result["stage"]["entered"]["ok"])
        self.assertTrue(result["stage"]["thinking"]["ok"])
        self.assertTrue(stage_params["entered"]["allow_foreground_takeover"])
        self.assertTrue(stage_params["thinking"]["allow_foreground_takeover"])

    def test_stage_not_ready_prevents_action_input(self):
        with mock.patch.object(
            self.daemon,
            "execution_stage",
            return_value={"ok": False, "mode": "split"},
        ), mock.patch.object(
            self.daemon,
            "thinking_stage",
            return_value={"ok": True, "mode": "split"},
        ), mock.patch.object(
            agent_daemon, "instrumented_move_to"
        ) as move:
            result = self.daemon.handle({
                "method": "action",
                "params": {
                    "op": "move",
                    "x": 30,
                    "y": 40,
                    "wait": True,
                    "wait_ms": 2000,
                },
            })
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["kind"], "stage_not_ready")
        move.assert_not_called()

    def test_action_batch_cannot_explicitly_disable_stage(self):
        with mock.patch.object(self.daemon, "action") as action:
            with self.assertRaises(agent_daemon.AgentRequestError) as caught:
                self.daemon.handle({
                    "method": "batch",
                    "params": {
                        "stage": False,
                        "steps": [{
                            "method": "action",
                            "params": {"op": "move", "x": 1, "y": 2},
                        }],
                    },
                })
        self.assertEqual(
            caught.exception.kind, "stage_required_for_action_batch"
        )
        action.assert_not_called()

    def test_clipboard_input_uses_restore_transaction(self):
        transaction = {"token": "clipboard-transaction"}
        restore = {
            "restored": True,
            "reason": "previous_text_restored",
            "history_excluded": True,
        }
        with mock.patch.object(
            agent_daemon,
            "replace_clipboard_text",
            return_value=transaction,
        ) as replace, mock.patch.object(
            agent_daemon,
            "finish_clipboard_text",
            return_value=restore,
        ) as finish, mock.patch.object(
            agent_daemon.BASE, "press_combo"
        ) as paste, mock.patch.object(
            agent_daemon.BASE, "cursor_position", return_value=(10, 20)
        ):
            result = self.daemon.action({
                "op": "type",
                "text": "中文输入",
                "use_clipboard": True,
                "wait": True,
                "wait_ms": 2000,
            }, _rpc_auto_stage=False)
        self.assertTrue(result["ok"])
        replace.assert_called_once_with("中文输入")
        paste.assert_called_once_with("ctrl+v")
        finish.assert_called_once_with(transaction)
        self.assertEqual(
            result["result"]["clipboard_restore"]["reason"],
            "previous_text_restored",
        )

    def test_policy_status_reports_code_enforced_rules(self):
        result = self.daemon.handle({"method": "policy_status", "params": {}})
        self.assertTrue(result["ok"])
        policy = result["policy"]
        self.assertIn("explicit acknowledge_draft", policy["draft_acknowledgement"])
        self.assertIn("observed transition evidence", policy["wait_ready"])
        self.assertIn("rejected", policy["action_batch_stage"])
        self.assertIn("prepare_window", policy["window_policy"])
        self.assertIn("yield", policy["foreground_ownership"])


if __name__ == "__main__":
    unittest.main()
