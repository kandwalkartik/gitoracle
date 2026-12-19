"""Offline M1 acceptance and regression tests."""
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import unittest

from analysis import analyze, index_directory, index_sources
from analysis.graph import DependencyGraph
from analysis.models import Edge, Location
from analysis.resolver import resolve

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "signature_change"


def report(base, head, **kwargs):
    return analyze(index_sources(base), index_sources(head), **kwargs)


def verified(result):
    return [f for f in result["findings"] if f["status"] == "VERIFIED_STATIC"]


def scenarios(old, new, consumer="from lib import f\ndef run():\n    return f(1)\n"):
    return report({"lib.py": old, "consumer.py": consumer}, {"lib.py": new, "consumer.py": consumer})


class AnalysisTests(unittest.TestCase):
    def test_fixture_signature_and_transitive_impact(self):
        result = analyze(index_directory(FIXTURES / "base"), index_directory(FIXTURES / "head"))
        self.assertEqual(result["summary"]["changed_symbols"], 1)
        self.assertEqual(result["summary"]["VERIFIED_STATIC"], 1)
        self.assertEqual(result["summary"]["UNRESOLVED"], 0)
        finding = verified(result)[0]
        self.assertEqual(finding["rule"], "PY_SIGNATURE_INCOMPATIBLE")
        self.assertEqual(finding["subject"], "agent:ask")
        self.assertEqual(finding["head_evidence"][1]["path"], "agent.py")
        self.assertEqual(finding["head_evidence"][1]["line"], 5)
        affected = [f for f in result["findings"] if f["subject"] == "api:chat"]
        self.assertTrue(any(len(f["path"]) == 2 for f in affected))
        self.assertEqual(result["analysis_limits"]["llm_calls"], 0)
        self.assertEqual(result["analysis_limits"]["github_calls"], 0)

    def test_optional_argument_not_incompatible(self):
        self.assertFalse(verified(scenarios("def f(x): pass", "def f(x, y=0): pass")))

    def test_new_required_positional_argument(self):
        self.assertEqual(len(verified(scenarios("def f(x): pass", "def f(x, y): pass"))), 1)

    def test_head_caller_fixed(self):
        result = report(
            {"lib.py": "def f(x): pass", "a.py": "from lib import f\ndef run(): return f(1)"},
            {"lib.py": "def f(x,y): pass", "a.py": "from lib import f\ndef run(): return f(1,2)"},
        )
        self.assertFalse(verified(result))

    def test_preexisting_incompatible_call_not_attributed_to_change(self):
        self.assertFalse(verified(scenarios("def f(x,y): pass", "def f(x,y,z): pass")))

    def test_keyword_only_argument(self):
        self.assertEqual(len(verified(scenarios("def f(x): pass", "def f(x, *, y): pass"))), 1)

    def test_positional_only_to_keyword_only(self):
        self.assertEqual(len(verified(scenarios("def f(x, /): pass", "def f(*, x): pass"))), 1)

    def test_module_alias(self):
        result = scenarios("def f(x): pass", "def f(x,y): pass", "import lib as l\ndef run(): return l.f(1)")
        self.assertEqual(len(verified(result)), 1)

    def test_symbol_alias(self):
        result = scenarios("def f(x): pass", "def f(x,y): pass", "from lib import f as other\ndef run(): return other(1)")
        self.assertEqual(len(verified(result)), 1)

    def test_local_shadowing(self):
        result = scenarios("def f(x): pass", "def f(x,y): pass", "from lib import f\ndef run(f): return f(1)")
        self.assertFalse(verified(result))
        self.assertGreater(result["summary"]["UNRESOLVED"], 0)

    def test_later_local_rebinding(self):
        result = scenarios("def f(x): pass", "def f(x,y): pass", "from lib import f\ndef run():\n    f(1)\n    f = lambda x: x")
        self.assertFalse(verified(result))

    def test_decorated_target_not_verified(self):
        self.assertFalse(verified(scenarios("def f(x): pass", "@wrapper\ndef f(x,y): pass")))

    def test_star_arguments_not_verified(self):
        result = scenarios("def f(x): pass", "def f(x,y): pass", "from lib import f\ndef run(args): return f(*args)")
        self.assertFalse(verified(result))
        self.assertTrue(any("star argument" in x["message"] for x in result["findings"]))

    def test_removed_explicit_import(self):
        result = scenarios("def f(x): pass", "def g(x): pass")
        self.assertEqual([f["rule"] for f in verified(result)], ["PY_REMOVED_IMPORTED_FUNCTION"])

    def test_dynamic_module_not_declared_broken(self):
        self.assertFalse(verified(scenarios("def f(x): pass", "def __getattr__(name): return lambda x: x")))

    def test_alternate_binding_not_declared_removed(self):
        self.assertFalse(verified(scenarios("def f(x): pass", "f = lambda x: x")))

    def test_parse_error_not_declared_broken(self):
        result = scenarios("def f(x): pass", "def f(")
        self.assertFalse(verified(result))
        self.assertEqual(result["summary"]["changed_symbols"], 0)
        self.assertTrue(any("parse failed" in x["message"] for x in result["findings"]))

    def test_unchanged_snapshot(self):
        files = {"lib.py": "def f(x): pass", "c.py": "from lib import f\ndef run(): return f(1)"}
        result = report(files, files)
        self.assertEqual(result["summary"]["changed_symbols"], 0)
        self.assertEqual(result["summary"]["POTENTIAL_IMPACT"], 0)
        self.assertEqual(result["base"]["content_sha256"], result["head"]["content_sha256"])

    def test_graph_cycles_and_bounds(self):
        loc = Location("a.py", 1, 1)
        graph = DependencyGraph((Edge("a", "b", "calls", loc), Edge("b", "a", "calls", loc), Edge("c", "b", "calls", loc)))
        walk = graph.reverse_reachable("a")
        self.assertEqual({x.node for x in walk.reachable}, {"b", "c"})
        self.assertFalse(walk.truncated)
        limited = graph.reverse_reachable("a", max_depth=1)
        self.assertTrue(limited.truncated)
        self.assertEqual([x.node for x in limited.reachable], ["b"])
        self.assertTrue(graph.reverse_reachable("a", max_nodes=1).truncated)

    def test_ambiguous_module_not_verified(self):
        base = {"lib.py": "def f(x): pass", "consumer.py": "from lib import f\ndef run(): return f(1)"}
        head = {**base, "lib.py": "def f(x,y): pass", "lib/__init__.py": "def f(x,y): pass"}
        self.assertFalse(verified(report(base, head)))

    def test_digest_order_independence_and_immutability(self):
        a = index_sources({"b.py": "def y(): pass", "a.py": "def x(): pass"})
        b = index_sources({"a.py": "def x(): pass", "b.py": "def y(): pass"})
        self.assertEqual(a, b)
        with self.assertRaises(AttributeError):
            a.digest = "altered"

    def test_source_not_executed_and_symlink_skipped(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            trap = root / "marker"
            (root / "trap.py").write_text(f"open({str(trap)!r}, 'w').write('executed')\n", encoding="utf-8")
            (root / "linked.py").symlink_to(root / "trap.py")
            snapshot = index_directory(root)
            self.assertEqual(len(snapshot.modules), 1)
            self.assertFalse(trap.exists())

    def test_direct_monkeypatch_is_not_verified(self):
        files = {"lib.py": "def f(x): pass", "c.py": "from lib import f\ndef run(): return f(1)",
                 "patch.py": "def patch():\n    import lib as l\n    l.f = lambda x: x"}
        result = report(files, {**files, "lib.py": "def f(x,y): pass"})
        self.assertFalse(verified(result))
        self.assertTrue(any("attribute mutation" in f["message"] for f in result["findings"]))

    def test_literal_setattr_is_not_verified(self):
        files = {"lib.py": "def f(x): pass", "c.py": "import lib\ndef run(): return lib.f(1)",
                 "patch.py": "import lib\nsetattr(lib, 'f', lambda x: x)"}
        self.assertFalse(verified(report(files, {**files, "lib.py": "def f(x,y): pass"})))

    def test_invalid_path_rejected(self):
        with self.assertRaises(ValueError):
            index_sources({"../escape.py": "pass"})

    def test_cli_reports_json_no_dependencies(self):
        process = subprocess.run([sys.executable, "-m", "analysis", str(FIXTURES / "base"), str(FIXTURES / "head")],
                                 cwd=ROOT, capture_output=True, text=True, check=True)
        output = json.loads(process.stdout)
        self.assertEqual(output["summary"]["VERIFIED_STATIC"], 1)


if __name__ == "__main__":
    unittest.main()
