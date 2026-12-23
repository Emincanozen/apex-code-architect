"""Tests for ast_blast_radius.py: each one builds a tiny repository and reads the report."""
from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import ast_blast_radius as abr  # noqa: E402


class RepoCase(unittest.TestCase):
    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name).resolve()

    def write(self, files: dict[str, str]) -> None:
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    def run_cli(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["ast_blast_radius.py", str(self.root), *args]):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                code = abr.main()
        return code, out.getvalue()

    def report(self, *args: str) -> dict:
        return json.loads(self.run_cli(*args, "--format", "json")[1])

    def git(self, *args: str) -> None:
        identity = ["-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false"]
        subprocess.run(["git", "-C", str(self.root), *identity, *args], check=True, capture_output=True, timeout=60)

    def commit(self) -> None:
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "start")


class PythonDependents(RepoCase):
    def test_direct_indirect_and_tests(self) -> None:
        self.write({
            "app/__init__.py": "",
            "app/money.py": "def cents(x):\n    return int(x * 100)\n",
            "app/cart.py": "from app.money import cents\n",
            "app/api.py": "from . import cart\n",
            "tests/test_cart.py": "from app.cart import cents\n",
        })
        impact = self.report("--file", "app/money.py")["impact"][0]
        self.assertEqual(impact["direct"], ["app/cart.py"])
        self.assertEqual(impact["indirect"], ["app/api.py"])
        self.assertEqual(impact["tests"], ["tests/test_cart.py"])

    def test_missing_module_is_reported_and_strict_fails(self) -> None:
        self.write({"app/__init__.py": "", "app/api.py": "from app.gone import x\n"})
        self.assertIn("app/api.py", self.report()["problems"])
        self.assertEqual(self.run_cli("--strict")[0], 1)
        self.assertEqual(self.run_cli()[0], 0)

    def test_syntax_error_does_not_crash(self) -> None:
        self.write({"broken.py": "def broken(:\n", "fine.py": "x = 1\n"})
        self.assertIn("syntax error", self.report()["problems"]["broken.py"][0])


class JavaScriptDependents(RepoCase):
    def test_relative_import_alias_and_workspace(self) -> None:
        self.write({
            "tsconfig.json": '{ "compilerOptions": { "baseUrl": ".", "paths": { "@/*": ["src/*"], } } }',
            "src/price.ts": "export const price = 1;\n",
            "src/cart.ts": "import { price } from './price';\n",
            "src/page.tsx": "import { price } from '@/price';\n",
            "packages/ui/package.json": '{ "name": "@shop/ui" }',
            "packages/ui/src/index.ts": "export { price } from '../../../src/price';\n",
            "src/app.ts": "import { price } from '@shop/ui';\n",
            "src/price.test.ts": "import { price } from './price';\n",
        })
        impact = self.report("--file", "src/price.ts")["impact"][0]
        self.assertEqual(impact["direct"], ["packages/ui/src/index.ts", "src/cart.ts", "src/page.tsx"])
        self.assertEqual(impact["indirect"], ["src/app.ts"])
        self.assertEqual(impact["tests"], ["src/price.test.ts"])

    def test_commented_import_is_ignored_and_dead_import_is_not(self) -> None:
        self.write({"a.js": "// import './gone';\n", "b.js": "import './missing';\n"})
        self.assertEqual(list(self.report()["problems"]), ["b.js"])


class ChangedFiles(RepoCase):
    SIMPLE = "def pick(a):\n    return a\n"
    COMPLEX = "def pick(a):\n" + "".join(f"    if a == {n}:\n        return {n}\n" for n in range(5))

    def test_only_a_function_that_got_worse_is_a_regression(self) -> None:
        self.write({"old.py": self.COMPLEX.replace("pick", "legacy"), "new.py": self.SIMPLE})
        self.commit()
        self.write({"new.py": self.COMPLEX, "old.py": self.COMPLEX.replace("pick", "legacy") + "\nX = 1\n"})
        result = self.report("--changed", "--max-complexity", "4")
        self.assertEqual([r["function"] for r in result["regressions"]], ["pick"])
        self.assertEqual(self.run_cli("--changed", "--max-complexity", "4", "--strict")[0], 1)

    def test_deleting_a_used_file_fails_strict(self) -> None:
        self.write({"src/a.js": "export const a = 1;\n", "src/b.js": "import { a } from './a';\n"})
        self.commit()
        (self.root / "src/a.js").unlink()
        code, text = self.run_cli("--changed", "--strict")
        self.assertEqual(code, 1)
        self.assertIn("'./a' does not resolve", text)


class Complexity(unittest.TestCase):
    def test_python_counts_branches_and_boolean_operators(self) -> None:
        source = "def f(a, b, c):\n    if a and b or c:\n        return 1\n    for x in a:\n        pass\n"
        self.assertEqual(abr.functions_of("f.py", source)["f"][1], 5)

    def test_javascript_ignores_keywords_inside_strings(self) -> None:
        source = "function f(a) {\n  if (a) return 'if while for';\n  return a ?? 1;\n}\n"
        self.assertEqual(abr.functions_of("f.js", source)["f"][1], 3)


class CommandLine(RepoCase):
    def test_unknown_folder_exits_two(self) -> None:
        with mock.patch.object(sys, "argv", ["x", str(self.root / "nowhere")]), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(abr.main(), 2)

    def test_nothing_is_written_in_the_repository(self) -> None:
        self.write({"a.py": "import b\n", "b.py": "x = 1\n"})
        before = sorted(p.name for p in self.root.rglob("*"))
        self.run_cli("--file", "b.py")
        self.assertEqual(before, sorted(p.name for p in self.root.rglob("*")))


if __name__ == "__main__":
    unittest.main()
