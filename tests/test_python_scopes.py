"""
Python undefined-name analysis: valid code must stay clean (no false alarms fed to the
self-correction loop) and genuinely unresolvable names must still be caught.
"""

import sys
import unittest

from astrix.compiler.python_engine import PythonCompilerEngine

VALID = {
    "dict comprehension tuple target": "d = {k: v for k, v in [('a', 1)]}\nprint(d)\n",
    "nested comprehension": "m = [[c for c in row] for row in [[1]]]\n",
    "generator with condition": "print(sum(x for x in range(5) if x % 2))\n",
    "lambda args": "f = lambda a, b=1, *rest, **kw: a + b\n",
    "walrus": "import re\nif (m := re.match('a', 'a')):\n    print(m)\n",
    "walrus in comprehension": "vals = [y for x in range(3) if (y := x * 2)]\nprint(y)\n",
    "match case captures": (
        "def f(x):\n    match x:\n        case [a, b]:\n            return a + b\n"
        "        case {'k': v}:\n            return v\n        case Point(x=px):\n            return px\n"
        "        case _:\n            return 0\nclass Point:\n    x = 0\n"
    ),
    "keyword-only and positional-only args": "def f(a, /, b, *, c):\n    return a + b + c\n",
    "nonlocal": "def outer():\n    n = 0\n    def inc():\n        nonlocal n\n        n += 1\n    inc()\n    return n\n",
    "global assigned in function": "def setup():\n    global CONFIG\n    CONFIG = {}\ndef use():\n    return CONFIG\n",
    "function defined later": "def main():\n    return helper()\ndef helper():\n    return 1\n",
    "forward reference annotation": "from __future__ import annotations\ndef f(x: Foo) -> Foo: ...\nclass Foo: ...\n",
    "string annotation": "def f(x: 'Foo') -> 'Foo': ...\nclass Foo: ...\n",
    "except as": "try:\n    pass\nexcept (ValueError, OSError) as e:\n    print(e)\n",
    "with as": "with open(__file__) as fh, open(__file__) as gh:\n    print(fh, gh)\n",
    "try import fallback": "try:\n    import ujson as json\nexcept ImportError:\n    import json\nprint(json)\n",
    "decorators and class body": (
        "import functools\nclass A:\n    @staticmethod\n    def s():\n        return A\n"
        "    @functools.lru_cache\n    def m(self):\n        return super().__repr__() + str(__class__)\n"
    ),
    "for else and del": "for i in range(2):\n    pass\nelse:\n    print(i)\ndel i\n",
    "fstring": "name = 'x'\nprint(f'{name!r:>10}')\n",
    "async comprehension": "async def f(src):\n    return [x async for x in src]\n",
    "builtins and dunders": "print(__name__, __file__, NotImplemented, Ellipsis, NotImplementedError if True else 0)\n",
}

if sys.version_info >= (3, 12):
    VALID["type parameters"] = "def first[T](xs: list[T]) -> T:\n    return xs[0]\nclass Box[T]:\n    item: T\n"

BROKEN = {
    "undefined name": ("print(totl)\n", ["totl"]),
    "missing import": ("json.dumps({})\n", ["json"]),
    "undefined inside function": ("def f():\n    return missing_helper()\n", ["missing_helper"]),
    "class attribute read from method": ("class A:\n    attr = 1\n    def m(self):\n        return attr\n", ["attr"]),
    "comprehension variable leaks": ("xs = [i for i in range(3)]\nprint(i)\n", ["i"]),
    "typo in comprehension": ("vals = [v * factor for v in range(3)]\n", ["factor"]),
    "undefined in lambda": ("f = lambda a: a + offset\n", ["offset"]),
    "undefined default value": ("def f(x=DEFAULT):\n    return x\n", ["DEFAULT"]),
    "undefined decorator": ("@cached\ndef f():\n    pass\n", ["cached"]),
}


def undefined_names(code):
    res = PythonCompilerEngine().compile_and_analyze(code)
    return res, [d.message.split("'")[1] for d in res.diagnostics if d.code == "PY_UNDEFINED_SYMBOL"]


class TestPythonScopes(unittest.TestCase):

    def test_valid_code_has_no_false_alarms(self):
        for name, code in VALID.items():
            with self.subTest(name):
                res, names = undefined_names(code)
                self.assertTrue(res.is_success, f"{name}: {res.get_error_log()}")
                self.assertEqual(names, [])

    def test_real_errors_are_caught(self):
        for name, (code, expected) in BROKEN.items():
            with self.subTest(name):
                res, names = undefined_names(code)
                self.assertFalse(res.is_success, name)
                self.assertEqual(names, expected)

    def test_reports_line_and_column(self):
        res = PythonCompilerEngine().compile_and_analyze("x = 1\n\ndef f():\n    return x + missing\n")
        diag = next(d for d in res.diagnostics if d.code == "PY_UNDEFINED_SYMBOL")
        self.assertEqual((diag.line, diag.column), (4, 16))  # 1-based
        self.assertIn("missing", diag.source_line)

    def test_dynamic_namespace_disables_undefined_check(self):
        for code in (
            "from os.path import *\nprint(join('a', 'b'))\n",
            "try:\n    from json import *\nexcept ImportError:\n    pass\nprint(dumps)\n",
            "globals()['X'] = 1\nprint(X)\n",
        ):
            with self.subTest(code):
                res = PythonCompilerEngine().compile_and_analyze(code)
                self.assertTrue(res.is_success, res.get_error_log())
                self.assertIn("PY_DYNAMIC_NAMESPACE", [d.code for d in res.diagnostics])

    def test_method_parameters_in_large_class(self):
        # Regression: CPython 3.14 symtable can report parameters as both local and global.
        methods = "".join(f"    def m{i}(self, a, b):\n        return self.x + a + b\n" for i in range(40))
        res = PythonCompilerEngine().compile_and_analyze("class A:\n    x = 1\n" + methods)
        self.assertTrue(res.is_success, res.get_error_log())

    def test_syntax_error_still_reported(self):
        res = PythonCompilerEngine().compile_and_analyze("def f(:\n    pass\n")
        self.assertEqual([d.code for d in res.diagnostics], ["PY_SYNTAX_ERROR"])


if __name__ == "__main__":
    unittest.main()
