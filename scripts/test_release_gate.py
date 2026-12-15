from pathlib import Path
import json
import tempfile
import sys
import unittest
from unittest.mock import patch

from check_ci_result import check
from start_services import comfy_headers, public_comfy_enabled, render_gateway

class GatewayConfigurationTests(unittest.TestCase):
    def test_access_mode_is_explicit_and_default_is_protected(self):
        self.assertFalse(public_comfy_enabled({}))
        self.assertFalse(public_comfy_enabled({"COMFYUI_PUBLIC":"0"}))
        self.assertTrue(public_comfy_enabled({"COMFYUI_PUBLIC":"1"}))
        with self.assertRaises(RuntimeError):
            public_comfy_enabled({"COMFYUI_PUBLIC":"yes"})
        self.assertIn("basic_auth",render_gateway("$2fixture"))
        self.assertNotIn("basic_auth",render_gateway(None))
        self.assertIn("reverse_proxy 127.0.0.1:8189",render_gateway(None))
        self.assertEqual(comfy_headers(None),{})


class ReleaseGateTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.result = {
            "run": "current", "status": "PASS", "inputs": "a"*64,
            "gates": {f"V{i:02}":"PASS" for i in range(1,9)}
        }

    def save(self, code="0\n"):
        (self.root/"status").write_text(code)
        (self.root/"result.json").write_text(json.dumps(self.result))

    def test_current_pass(self):
        self.save()
        check(self.root, "current")

    def test_preflight_failure_names_causal_stage_and_location(self):
        self.result.update(status="FAIL", failing_stage="AreYouOkay: browser diagnostics", exception="AssertionError",
                           frames=[{"file":"preflight.py", "line":81}])
        self.save("1\n")
        with self.assertRaisesRegex(ValueError, r"AreYouOkay: browser diagnostics.*preflight.py:81"):
            check(self.root, "current")

    def test_stale_incomplete_missing_and_invalid_do_not_pass(self):
        self.save()
        with self.assertRaisesRegex(ValueError, "different run"):
            check(self.root, "other")
        self.result["gates"]["V02"] = "NOT_RUN"
        self.save()
        with self.assertRaisesRegex(ValueError, "mandatory"):
            check(self.root, "current")
        self.save("invalid\n")
        with self.assertRaisesRegex(ValueError, "Browser preflight failed"):
            check(self.root, "current")
        (self.root/"status").unlink()
        with self.assertRaises(FileNotFoundError):
            check(self.root, "current")
        (self.root/"result.json").write_text("{")
        with self.assertRaises(ValueError):
            check(self.root, "current")


class ImportDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        with patch.object(sys, "argv", ["preflight.py", ".", "fixture"]):
            import preflight
        self.pf = preflight
        self.event = dict(kind="request failed", path=None, network_error="net::ERR_ABORTED",
                          method="GET", resource_type="fetch", navigation=False)
        self.browser = object()
        self.workflow = {"nodes": []}

    def test_frontend_exception_signature_excludes_user_data(self):
        detail = self.pf.safe_frontend_exception(
            "TypeError: Cannot read properties of null (reading 'map'); private-prompt\n"
            "    at collectReservedLinkIds (http://127.0.0.1:8188/assets/litegraph-z9lPPcqp.js:9:10)\n"
            "    at https://other.example/secret",
            self.pf.URL,
        )
        self.assertEqual(detail["signature"], "null floating-link array in LiteGraph")
        self.assertEqual(detail["frames"], [{"path":"/assets/litegraph-z9lPPcqp.js","line":9,"column":10}])
        self.assertNotIn("private-prompt", str(detail))
        self.assertNotIn("other.example", str(detail))

    def test_one_fresh_reopen_preserves_attempt_identity(self):
        failure = self.pf.BrowserDiagnosticsError([self.event])
        for label in ("AreYouOkay","AreYouOkayReopened"):
            with self.subTest(label=label):
                with patch.object(self.pf, "inspect", side_effect=[failure, "verified"]) as inspect:
                    self.assertEqual(self.pf.inspect_with_replay(self.browser,self.workflow,label), "verified")
                self.assertEqual(inspect.call_count, 2)
                self.assertEqual(inspect.call_args.args, (self.browser,self.workflow,label))
                self.assertEqual(inspect.call_args.kwargs, {"evidence_suffix":"-retry"})

    def test_only_the_reviewed_folder_path_cancellation_can_be_rechecked(self):
        event = {**self.event, "path":self.pf.FOLDER_PATHS, "resource_type":"xhr",
                 "stage":"AreYouOkay: active workflow tab"}
        self.assertTrue(self.pf.superseded_folder_scan([event]))
        self.assertFalse(self.pf.superseded_folder_scan([{**event, "stage":"AreYouOkay: editor readiness"}]))
        self.assertFalse(self.pf.superseded_folder_scan([{**event, "path":"/internal/<route>"}]))
        self.assertFalse(self.pf.isolated_cancel([event]))

    def test_repeated_cancellation_remains_fatal(self):
        failure = self.pf.BrowserDiagnosticsError([self.event])
        with patch.object(self.pf, "inspect", side_effect=failure) as inspect:
            with self.assertRaises(self.pf.BrowserDiagnosticsError):
                self.pf.inspect_with_replay(self.browser,self.workflow,"AreYouOkayReopened")
        self.assertEqual(inspect.call_count, 2)

    def test_critical_and_multiple_events_never_yield_a_retry(self):
        cases = [
            [{**self.event, "path":"/api/userdata/<file>"}],
            [{**self.event, "path":"/assets/load.js"}],
            [{**self.event, "navigation":True}],
            [{**self.event, "resource_type":"script"}],
            [{**self.event, "method":"POST"}],
            [{**self.event, "network_error":"net::ERR_CONNECTION_REFUSED"}],
            [self.event, self.event],
            [{"kind":"page exception"}],
            [{"kind":"HTTP response", "status":500}],
        ]
        for events in cases:
            with self.subTest(events=events):
                failure=self.pf.BrowserDiagnosticsError(events)
                with patch.object(self.pf, "inspect", side_effect=failure) as inspect:
                    with self.assertRaises(self.pf.BrowserDiagnosticsError):
                        self.pf.inspect_with_replay(self.browser,self.workflow,"AreYouOkayReopened")
                inspect.assert_called_once()

if __name__=="__main__":
    unittest.main()
