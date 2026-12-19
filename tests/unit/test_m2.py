"""M2 coverage: exact receiver inference, abstention, imports, and test selection."""
import unittest
from analysis import analyze, index_sources


def compare(old, new, caller, additional=None):
    files = {"lib.py": old, "app.py": caller, **(additional or {})}
    return analyze(index_sources(files), index_sources({**files, "lib.py": new}))


def verified(result):
    return [f for f in result["findings"] if f["status"] == "VERIFIED_STATIC"]


BASE = "class A:\n    def f(self, x): return x\n"
HEAD = "class A:\n    def f(self, x, *, y): return x+y\n"
CALL = "from lib import A\ndef run():\n    a=A()\n    return a.f(1)\n"


class M2Tests(unittest.TestCase):
    def test_exact_instance_method(self):
        result = compare(BASE, HEAD, CALL)
        self.assertEqual(len(verified(result)), 1)
        self.assertIn("lib:A.f", verified(result)[0]["message"])
        self.assertEqual(result["summary"]["changed_symbols"], 1)

    def test_same_file_instance(self):
        result = compare(BASE + "\ndef run():\n    a=A()\n    return a.f(1)", HEAD + "\ndef run():\n    a=A()\n    return a.f(1)", "")
        self.assertEqual(len(verified(result)), 1)

    def test_inherited_method(self):
        result = compare(BASE + "class B(A): pass\n", HEAD + "class B(A): pass\n", CALL.replace(" A", " B").replace("a=A()", "a=B()"))
        self.assertEqual(len(verified(result)), 1)

    def test_override_masks_base_method(self):
        child = "class B(A):\n    def f(self, x): return x\n"
        result = compare(BASE+child, HEAD+child, CALL.replace(" A", " B").replace("a=A()", "a=B()"))
        self.assertFalse(verified(result))

    def test_constructor_required_argument(self):
        result = compare("class A:\n    def __init__(self): pass", "class A:\n    def __init__(self, *, key): pass", "from lib import A\ndef run(): return A()")
        self.assertEqual(len(verified(result)), 1)
        self.assertIn("__init__", verified(result)[0]["message"])

    def test_static_method(self):
        result = compare("class A:\n    @staticmethod\n    def f(x): pass", "class A:\n    @staticmethod\n    def f(x,y): pass", "from lib import A\ndef run(): return A.f(1)")
        self.assertEqual(len(verified(result)), 1)

    def test_class_method(self):
        result = compare("class A:\n    @classmethod\n    def f(cls,x): pass", "class A:\n    @classmethod\n    def f(cls,x,y): pass", "from lib import A\ndef run(): return A.f(1)")
        self.assertEqual(len(verified(result)), 1)

    def test_unbound_method_explicit_receiver(self):
        result = compare(BASE, HEAD, "from lib import A\ndef run(other): return A.f(other,1)")
        self.assertEqual(len(verified(result)), 1)

    def test_virtual_self_is_potential_not_verified(self):
        helper = "    def run(self): return self.f(1)\n"
        result = compare(BASE+helper, HEAD+helper, "")
        self.assertFalse(verified(result))
        self.assertTrue(any(f["subject"] == "lib:A.run" and f["status"] == "POTENTIAL_IMPACT" for f in result["findings"]))
        self.assertTrue(any("virtual self" in f["message"] for f in result["findings"]))

    def test_multiple_inheritance_abstains(self):
        child = "class B: pass\nclass C(A,B): pass\n"
        result = compare(BASE+child, HEAD+child, CALL.replace(" A", " C").replace("a=A()", "a=C()"))
        self.assertFalse(verified(result))

    def test_external_base_abstains(self):
        result = compare(BASE.replace("class A:", "class A(External):"), HEAD.replace("class A:", "class A(External):"), CALL)
        self.assertFalse(verified(result))

    def test_dynamic_class_abstains(self):
        hook = "    def __getattribute__(self, name): return lambda *a: 1\n"
        self.assertFalse(verified(compare(BASE+hook, HEAD+hook, CALL)))

    def test_class_patch_abstains(self):
        patch = {"patch.py": "from lib import A\nA.f = lambda self,x: x"}
        self.assertFalse(verified(compare(BASE, HEAD, CALL, patch)))

    def test_relative_class_patch_abstains(self):
        base = {"p/__init__.py": "", "p/lib.py": BASE, "p/patch.py": "from .lib import A\nA.f = lambda self,x: x", "app.py": CALL.replace("from lib", "from p.lib")}
        result = analyze(index_sources(base), index_sources({**base,"p/lib.py": HEAD}))
        self.assertFalse(verified(result))

    def test_local_receiver_rebound_abstains(self):
        self.assertFalse(verified(compare(BASE, HEAD, CALL.replace("    return", "    a=other\n    return"))))

    def test_receiver_escape_abstains(self):
        self.assertFalse(verified(compare(BASE, HEAD, CALL.replace("    return", "    alias=a\n    alias.f=lambda x: x\n    return"))))

    def test_instance_attribute_shadowing(self):
        init = "    def __init__(self): self.f = lambda x: x\n"
        self.assertFalse(verified(compare(BASE+init, HEAD+init, CALL)))

    def test_conditional_constructor_abstains(self):
        self.assertFalse(verified(compare(BASE, HEAD, CALL.replace("    a=A()", "    if flag:\n        a=A()"))))

    def test_relative_import(self):
        base = {"p/__init__.py": "", "p/lib.py": "def f(x): return x", "p/run.py": "from .lib import f\ndef run(): return f(1)"}
        result = analyze(index_sources(base), index_sources({**base,"p/lib.py":"def f(x,y): return x+y"}))
        self.assertEqual(len(verified(result)), 1)

    def test_nested_relative_submodule(self):
        base = {"p/__init__.py":"", "p/sub/__init__.py":"", "p/lib.py":"def f(x): pass", "p/sub/run.py":"from .. import lib\ndef run(): return lib.f(1)"}
        result = analyze(index_sources(base), index_sources({**base,"p/lib.py":"def f(x,y): pass"}))
        self.assertEqual(len(verified(result)), 1)

    def test_dotted_import(self):
        base = {"p/__init__.py":"", "p/lib.py":"def f(x): pass", "run.py":"import p.lib\ndef run(): return p.lib.f(1)"}
        result = analyze(index_sources(base), index_sources({**base,"p/lib.py":"def f(x,y): pass"}))
        self.assertEqual(len(verified(result)), 1)

    def test_package_attribute_collision_abstains(self):
        base = {"p/__init__.py":"lib = object()", "p/lib.py":"def f(x): pass", "run.py":"from p import lib\ndef run(): return lib.f(1)"}
        result = analyze(index_sources(base), index_sources({**base,"p/lib.py":"def f(x,y): pass"}))
        self.assertFalse(verified(result))

    def test_removed_method(self):
        result = compare(BASE, "class A: pass", CALL)
        self.assertEqual([f["rule"] for f in verified(result)], ["PY_REMOVED_CALLED_SYMBOL"])

    def test_removed_method_with_inherited_fallback(self):
        old = "class Parent:\n    def f(self,x): return x\nclass A(Parent):\n    def f(self,x): return x+1"
        new = "class Parent:\n    def f(self,x): return x\nclass A(Parent): pass"
        self.assertFalse(verified(compare(old, new, CALL)))

    def test_renamed_function_qualified(self):
        result = compare("def f(x): pass", "def renamed(x): pass", "import lib\ndef run(): return lib.f(1)")
        self.assertEqual([f["rule"] for f in verified(result)], ["PY_REMOVED_CALLED_SYMBOL"])

    def test_keyword_renamed(self):
        result = compare("def f(x): pass", "def f(y): pass", "from lib import f\ndef run(): return f(x=1)")
        self.assertEqual(len(verified(result)), 1)

    def test_default_changed_behavior_only(self):
        result = compare("def f(x=1): return x", "def f(x=2): return x", "from lib import f\ndef run(): return f()")
        self.assertFalse(verified(result))
        self.assertEqual(result["summary"]["changed_symbols"], 1)
        self.assertGreater(result["summary"]["POTENTIAL_IMPACT"], 0)

    def test_class_removal_ambiguous_duplicate(self):
        result = compare(BASE, BASE+"class A: pass\n", CALL)
        self.assertFalse(verified(result))
        self.assertFalse(any(c["symbol"]=="lib:A.f" and c["kind"]=="REMOVED" for c in result["changes"]))

    def test_removed_class_import(self):
        self.assertEqual([f["rule"] for f in verified(compare(BASE,"class B: pass",CALL))], ["PY_REMOVED_IMPORTED_CLASS"])

    def test_method_renamed_and_import_impact(self):
        extra = {"tests/test_app.py":"from app import run\ndef test_it(): assert run()"}
        result = compare(BASE, BASE.replace("def f", "def g"), CALL, extra)
        cases = result["test_impact"]["test_cases"]
        self.assertEqual([c["test_id"] for c in cases], ["tests.test_app:test_it"])
        self.assertEqual(cases[0]["reasons"][0]["revision"], "base")

    def test_test_impact_excludes_unrelated_method_and_has_path(self):
        extra = {"tests/test_app.py":"from app import run\ndef test_it(): assert run()\ndef test_unrelated(): assert 1"}
        result = compare(BASE, HEAD, CALL, extra)
        test = result["test_impact"]["test_cases"]
        self.assertEqual([c["test_id"] for c in test], ["tests.test_app:test_it"])
        self.assertEqual(len(test[0]["reasons"][0]["path"]), 2)

    def test_import_only_candidate(self):
        extra = {"tests/test_lib.py":"from lib import f\ndef test_unrelated(): assert 1"}
        result = compare("def f(x): pass","def g(x): pass","",extra)
        self.assertFalse(result["test_impact"]["test_cases"])
        self.assertEqual(result["test_impact"]["recommended_files"], ["tests/test_lib.py"])

    def test_traversal_bound_applies_to_test_selection(self):
        files = {"lib.py":"def f(x): pass", "app.py":"from lib import f\ndef run(): return f(1)",
                 "tests/test_app.py":"from app import run\ndef test_it(): run()"}
        result = analyze(index_sources(files),index_sources({**files,"lib.py":"def f(x,y): pass"}),max_depth=1)
        self.assertTrue(result["test_impact"]["truncated"])
        self.assertFalse(result["test_impact"]["test_cases"])

    def test_unknown_module_attribute_mutation_abstains_on_removed_import(self):
        base = {"lib.py": "def f(x): pass", "app.py": "from lib import f\ndef run(): f(1)"}
        head = {**base, "lib.py": "def other(x): pass", "patch.py": "import lib\nsetattr(lib, attribute, lambda x: x)"}
        self.assertFalse(verified(analyze(index_sources(base), index_sources(head))))

    def test_dynamic_lookup_added_via_patch_abstains(self):
        patch = {"patch.py": "from lib import A\nA.__getattribute__=lambda self, name: lambda x: x"}
        self.assertFalse(verified(compare(BASE, HEAD, CALL, patch)))
