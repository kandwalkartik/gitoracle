"""End-to-end CLI test and isolated execution of only the built-in trusted fixture.

The analyzer never executes analyzed source. This harness explicitly runs the
known local fixture as independent ground truth, not arbitrary repositories.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "change_pipeline"
RUNTIME = """
import io, json, unittest
suite = unittest.defaultTestLoader.discover('tests')
result = unittest.TextTestRunner(stream=io.StringIO()).run(suite)
print(json.dumps({'ran': result.testsRun,
                  'failures': [t.id() for t, _ in result.failures],
                  'errors': [{'test': t.id(), 'exception': trace.splitlines()[-1]} for t, trace in result.errors]}))
"""


def run_fixture(revision):
    if revision not in {"base", "head"}:
        raise ValueError("only the built-in fixture can be executed")
    return json.loads(subprocess.check_output([sys.executable, "-c", RUNTIME], cwd=FIXTURE/revision,
                                             text=True, timeout=15, env={**os.environ, "PYTHONDONTWRITEBYTECODE":"1"}))


class EndToEndTests(unittest.TestCase):
    def test_cli_and_independent_runtime_results(self):
        command = [sys.executable, "-m", "analysis", str(FIXTURE/"base"), str(FIXTURE/"head")]
        actual = subprocess.check_output(command, cwd=ROOT, timeout=15, text=True)
        self.assertEqual(actual, subprocess.check_output(command, cwd=ROOT, timeout=15, text=True))
        report = json.loads(actual)
        static = [f for f in report["findings"] if f["status"] == "VERIFIED_STATIC"]
        self.assertEqual({(f["rule"], f["subject"]) for f in static},
            {("PY_SIGNATURE_INCOMPATIBLE", "payments.checkout:checkout"),
             ("PY_REMOVED_CALLED_SYMBOL", "payments.checkout:refund_order")})
        self.assertEqual(len(static), 2)
        for finding in static:
            self.assertTrue(finding["base_evidence"])
            self.assertTrue(finding["head_evidence"])
        self.assertEqual(report["summary"]["changed_symbols"], 4)
        self.assertEqual(report["analysis_limits"]["llm_calls"], 0)
        self.assertEqual(report["analysis_limits"]["github_calls"], 0)
        selected = {c["test_id"] for c in report["test_impact"]["test_cases"]}
        expected = {f"tests.test_payments:PaymentTests.test_{name}" for name in ("checkout", "refund", "total", "zero_total")}
        self.assertEqual(selected, expected)
        self.assertEqual(report["test_impact"]["recommended_files"], ["tests/test_payments.py"])
        self.assertFalse(report["test_impact"]["truncated"])
        base, head = run_fixture("base"), run_fixture("head")
        self.assertEqual(base, {"ran": 5, "failures": [], "errors": []})
        self.assertEqual(head["ran"], 5)
        self.assertEqual(head["failures"], ["test_payments.PaymentTests.test_total"])
        errors = {e["test"]: e["exception"].split(":")[0] for e in head["errors"]}
        self.assertEqual(errors, {"test_payments.PaymentTests.test_checkout": "TypeError",
                                  "test_payments.PaymentTests.test_refund": "AttributeError"})
        failed = set(head["failures"]) | set(errors)
        selected_runtime_ids = {t.removeprefix("tests.").replace(":", ".") for t in selected}
        self.assertTrue(failed <= selected_runtime_ids)
        self.assertIn("test_payments.PaymentTests.test_zero_total", selected_runtime_ids-failed)


if __name__ == "__main__":
    unittest.main()
