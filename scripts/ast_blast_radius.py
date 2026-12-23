#!/usr/bin/env python3
"""Who depends on this file, which tests cover it, and did my edit break anything?

Python is parsed with `ast`; JS/TS/Vue/Svelte imports are read from source text and
resolved like a bundler would (relative paths, tsconfig/jsconfig aliases, workspaces).

  ast_blast_radius.py REPO                      overview: most depended-on files, complex functions
  ast_blast_radius.py REPO --file src/a.ts      dependents and tests of one file (repeatable)
  ast_blast_radius.py REPO --changed [BASE]     same for every file changed since BASE (default HEAD)
  add --strict to exit 1 on a broken import, a syntax error, or a changed function
  that crossed --max-complexity.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
from collections import deque
from pathlib import Path

IGNORED = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".next", ".expo", "out", "coverage", "vendor"}
JS_EXT = [".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".vue", ".svelte"]
TEST_RE = re.compile(r"(^|/)(tests?|__tests__|e2e|spec)/|(^|/)test_[^/]+\.py$|_test\.py$|\.(test|spec)\.[cm]?[jt]sx?$")
IMPORT_RE = re.compile(r"""\bfrom\s*['"]([^'"\n]+)['"]|\bimport\s*\(?\s*['"]([^'"\n]+)['"]|\brequire\(\s*['"]([^'"\n]+)['"]""")
JS_FUNC_RE = re.compile(
    r"\bfunction\b\s*\*?\s*([\w$]*)\s*(?:<[^>{}]*>)?\s*\("
    r"|\b(?:const|let|var)\s+([\w$]+)\s*(?::[^=\n]+)?=\s*(?:async\s*)?(?:<[^>{}]*>\s*)?(?:\([^;{}]*?\)|[\w$]+)\s*(?::[^=;{}]+)?=>"
    r"|^[ \t]*(?:(?:public|private|protected|static|async|override|get|set)\s+)*([\w$]+)\s*\([^;{}]*\)\s*(?::[^;{}=]+)?\{",
    re.M,
)
JS_KEYWORDS = {"if", "for", "while", "switch", "catch", "function", "return", "with", "do", "else"}
JS_BRANCH_RE = re.compile(r"\b(?:if|for|while|case|catch)\b|&&|\|\||\?\?|\?(?![.?:)])")


def git(root: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


def list_sources(root: Path) -> list[str]:
    listed = git(root, "ls-files", "-co", "--exclude-standard")
    if listed is not None:
        names = [n for n in listed.splitlines() if (root / n).is_file()]
    else:
        names = []
        for current, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in IGNORED]
            names += [(Path(current) / f).relative_to(root).as_posix() for f in files]
    keep = [n for n in names if Path(n).suffix in {".py", *JS_EXT} and not IGNORED & set(Path(n).parts[:-1])]
    return sorted(set(keep))


def mask_js(src: str) -> str:
    """Blank out comments and string contents, keeping every offset unchanged."""
    out, i, n = list(src), 0, len(src)
    while i < n:
        two, ch = src[i : i + 2], src[i]
        if two in ("//", "/*"):
            end = src.find("\n" if two == "//" else "*/", i + 2)
            end = n if end < 0 else end + (0 if two == "//" else 2)
        elif ch in "'\"`":
            end = i + 1
            while end < n and src[end] != ch and not (ch != "`" and src[end] == "\n"):
                end += 2 if src[end] == "\\" else 1
            i, end = i + 1, min(end, n)
        else:
            i += 1
            continue
        for k in range(i, end):
            if out[k] != "\n":
                out[k] = " "
        i = end + (1 if end < n and src[end] == ch and ch in "'\"`" else 0)
    return "".join(out)


def strip_comments(src: str) -> str:
    return re.sub(r"/\*[\s\S]*?\*/|(?<![:'\"])//[^\n]*", "", src)


# ---------------------------------------------------------------- imports


class Resolver:
    def __init__(self, root: Path, files: list[str]):
        self.root, self.files = root, set(files)
        self.py: dict[str, list[str]] = {}
        for f in files:
            if f.endswith(".py"):
                for name in self._py_names(f):
                    self.py.setdefault(name, []).append(f)
        self.aliases = self._load_aliases()
        self.packages = self._load_packages()

    def _py_names(self, f: str) -> set[str]:
        parts = list(Path(f).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        names = {".".join(parts[i:]) for i in ([0, 1] if parts[:1] == ["src"] else [0]) if parts[i:]}
        folder, depth = (self.root / f).parent, 1
        while (folder / "__init__.py").exists() and folder != self.root:
            folder, depth = folder.parent, depth + 1
        if Path(f).stem == "__init__":
            depth -= 1
        if 0 < depth <= len(parts):
            names.add(".".join(parts[-depth:]))
        return names

    def python(self, f: str, tree: ast.AST) -> tuple[set[str], list[str]]:
        found, broken = set(), []
        folder = Path(f).parent
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    found |= self._py_lookup(alias.name, folder)
                    broken += self._py_missing(alias.name, None, node.lineno)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                base = node.module or ""
                found |= self._py_lookup(base, folder)
                for alias in node.names:
                    found |= self._py_lookup(f"{base}.{alias.name}", folder, exact=True)
                    broken += self._py_missing(base, alias.name, node.lineno)
            elif isinstance(node, ast.ImportFrom):
                base = folder
                for _ in range(node.level - 1):
                    base = base.parent
                target = base / Path(*(node.module or "").split(".")) if node.module else base
                hits = self._py_path(target)
                for alias in node.names:
                    hits |= self._py_path(target / alias.name)
                if not hits and not (self.root / target).is_dir():
                    broken.append(f"line {node.lineno}: from {'.' * node.level}{node.module or ''} import ...")
                found |= hits
        return found - {f}, broken

    def _py_missing(self, module: str, name: str | None, line: int) -> list[str]:
        """Report `import pkg.gone` or `from pkg import gone` when pkg lives in this repo."""
        top = module.split(".")[0]
        inits = [f for f in self.py.get(top, []) if f.endswith("__init__.py")]
        if not inits or top in sys.stdlib_module_names:
            return []
        hits = self.py.get(module, [])
        if not hits:
            inside = module.split(".")[1:]
            is_dir = any((self.root / f).parent.joinpath(*inside).is_dir() for f in inits)
            return [] if is_dir else [f"line {line}: import {module} not found in this repo"]
        if name in (None, "*") or f"{module}.{name}" in self.py or not hits[0].endswith("__init__.py"):
            return []
        text = (self.root / hits[0]).read_text(encoding="utf-8", errors="replace")
        known = re.search(rf"\b{re.escape(name)}\b|__getattr__|import \*", text) or (self.root / hits[0]).parent.joinpath(name).is_dir()
        return [] if known else [f"line {line}: from {module} import {name} not found in this repo"]

    def _py_path(self, target: Path) -> set[str]:
        return {c for c in (f"{target.as_posix()}.py", f"{target.as_posix()}/__init__.py") if c in self.files}

    def _py_lookup(self, name: str, folder: Path, exact: bool = False) -> set[str]:
        parts = name.split(".")
        stdlib = parts[0] in sys.stdlib_module_names
        for end in range(len(parts), 0, -1) if not exact else [len(parts)]:
            hits = self.py.get(".".join(parts[:end]), [])
            near = [h for h in hits if Path(h).parent == folder and not (self.root / folder / "__init__.py").exists()]
            if near:
                return set(near)
            if stdlib:
                continue
            if hits:
                return set(hits)
        return set()

    def _load_aliases(self) -> list[tuple[Path, str, list[str]]]:
        found = []
        for current, dirs, names in os.walk(self.root):
            dirs[:] = [d for d in dirs if d not in IGNORED]
            for name in names:
                if name not in ("tsconfig.json", "jsconfig.json", "tsconfig.app.json", "tsconfig.base.json"):
                    continue
                raw = (Path(current) / name).read_text(encoding="utf-8", errors="replace")
                raw = re.sub(r"/\*(?![^\"\n]*\")[\s\S]*?\*/|^\s*//[^\n]*|(?<=[,{\[])\s*//[^\n]*", "", raw, flags=re.M)
                try:
                    options = json.loads(re.sub(r",(\s*[}\]])", r"\1", raw)).get("compilerOptions", {})
                except (ValueError, AttributeError):
                    print(f"note: {name} in {current} could not be read, its aliases are ignored", file=sys.stderr)
                    continue
                base = Path(current).relative_to(self.root)
                for key, targets in (options.get("paths") or {}).items():
                    found.append((base, key, [os.path.normpath(base / options.get("baseUrl", ".") / t) for t in targets]))
        return sorted(found, key=lambda a: -len(a[0].parts))

    def _load_packages(self) -> dict[str, str]:
        found = {}
        for current, dirs, names in os.walk(self.root):
            dirs[:] = [d for d in dirs if d not in IGNORED]
            if "package.json" in names and Path(current) != self.root:
                try:
                    pkg = json.loads((Path(current) / "package.json").read_text(encoding="utf-8"))
                    found[pkg["name"]] = Path(current).relative_to(self.root).as_posix()
                except (ValueError, KeyError, TypeError, OSError):
                    pass
        return found

    def _js_path(self, base: str) -> str | None:
        base = os.path.normpath(base)
        stem = re.sub(r"\.([cm]?)jsx?$", "", base)
        options = [base, *(base + e for e in JS_EXT), *(stem + e for e in JS_EXT), *(f"{base}/index{e}" for e in JS_EXT)]
        return next((o for o in options if o in self.files), None)

    def javascript(self, f: str, src: str) -> tuple[set[str], list[str]]:
        found, broken = set(), []
        clean = strip_comments(src)
        for match in IMPORT_RE.finditer(clean):
            spec = next(g for g in match.groups() if g).split("?")[0]
            if spec.startswith("."):
                target = os.path.normpath((Path(f).parent / spec).as_posix())
                hit = self._js_path(target)
                if hit:
                    found.add(hit)
                elif not (self.root / target).exists() and "${" not in spec and not any(p in IGNORED or (p.startswith(".") and p != "..") for p in Path(target).parts):
                    broken.append(f"'{spec}' does not resolve")
                continue
            hit = self._alias(f, spec) or self._package(spec)
            if hit:
                found.add(hit)
        return found - {f}, broken

    def _alias(self, f: str, spec: str) -> str | None:
        for base, key, targets in self.aliases:
            if base.as_posix() != "." and not f.startswith(base.as_posix() + "/"):
                continue
            head = key.rstrip("*")
            if spec == key or (key.endswith("*") and spec.startswith(head)):
                for target in targets:
                    hit = self._js_path(target.replace("*", spec[len(head) :]))
                    if hit:
                        return hit
        return None

    def _package(self, spec: str) -> str | None:
        for name, folder in self.packages.items():
            if spec == name:
                return self._js_path(f"{folder}/src/index") or self._js_path(f"{folder}/index")
            if spec.startswith(name + "/"):
                rest = spec[len(name) + 1 :]
                return self._js_path(f"{folder}/{rest}") or self._js_path(f"{folder}/src/{rest}")
        return None


# ---------------------------------------------------------------- complexity


def py_complexity(fn: ast.AST) -> int:
    score, stack = 1, list(ast.iter_child_nodes(fn))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.IfExp, ast.comprehension)):
            score += 1
        elif isinstance(node, ast.BoolOp):
            score += len(node.values) - 1
        elif isinstance(node, ast.match_case) and not (isinstance(node.pattern, ast.MatchAs) and node.pattern.pattern is None):
            score += 1
        stack.extend(ast.iter_child_nodes(node))
    return score


def py_functions(tree: ast.AST) -> dict[str, tuple[int, int]]:
    found: dict[str, tuple[int, int]] = {}

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if not isinstance(child, ast.ClassDef):
                    found[prefix + child.name] = (child.lineno, py_complexity(child))
                visit(child, f"{prefix}{child.name}.")
            else:
                visit(child, prefix)

    visit(tree, "")
    return found


def js_functions(src: str) -> dict[str, tuple[int, int]]:
    masked = mask_js(src)
    spans = []
    for match in JS_FUNC_RE.finditer(masked):
        name = match.group(1) or match.group(2) or match.group(3) or "(anonymous)"
        if name in JS_KEYWORDS:
            continue
        if match.group(3):
            start = match.end() - 1
        else:
            depth, start = 0, match.end() - 1 if match.group(2) is None else match.end()
            while start < len(masked) and (depth or masked[start] != "{"):
                depth += {"(": 1, "[": 1, ")": -1, "]": -1}.get(masked[start], 0)
                if depth < 0 or (masked[start] in ";\n" and depth == 0 and match.group(2)):
                    break
                start += 1
        if start >= len(masked) or masked[start] != "{":
            end = masked.find("\n", start)
            end = len(masked) if end < 0 else end
        else:
            depth, end = 0, start
            while end < len(masked):
                depth += {"{": 1, "}": -1}.get(masked[end], 0)
                end += 1
                if depth == 0:
                    break
        spans.append((name, match.start(), start, end))
    found = {}
    for name, begin, start, end in spans:
        body = list(masked[start:end])
        for _, _, s2, e2 in spans:
            if start < s2 and e2 <= end:
                body[s2 - start : e2 - start] = " " * (e2 - s2)
        line = masked.count("\n", 0, begin + 1) + 1
        key = name if name not in found else f"{name}@{line}"
        found[key] = (line, 1 + len(JS_BRANCH_RE.findall("".join(body))))
    return found


def functions_of(path: str, src: str) -> dict[str, tuple[int, int]]:
    if path.endswith(".py"):
        try:
            return py_functions(ast.parse(src))
        except SyntaxError:
            return {}
    return js_functions(src)


# ---------------------------------------------------------------- report


def analyse(root: Path) -> dict:
    files = list_sources(root)
    resolver = Resolver(root, files)
    dependents: dict[str, set[str]] = {f: set() for f in files}
    problems, functions = {}, {}
    for f in files:
        src = (root / f).read_text(encoding="utf-8", errors="replace")
        broken: list[str] = []
        if f.endswith(".py"):
            try:
                tree = ast.parse(src)
                targets, broken = resolver.python(f, tree)
            except SyntaxError as exc:
                targets, broken = set(), [f"line {exc.lineno}: syntax error, {exc.msg}"]
        else:
            targets, broken = resolver.javascript(f, src)
        for target in targets:
            dependents[target].add(f)
        if broken:
            problems[f] = broken
        functions[f] = functions_of(f, src)
    return {"files": files, "dependents": dependents, "problems": problems, "functions": functions}


def reach(dependents: dict[str, set[str]], start: str) -> dict[str, int]:
    depth, queue = {start: 0}, deque([start])
    while queue:
        current = queue.popleft()
        for nxt in dependents.get(current, ()):
            if nxt not in depth:
                depth[nxt] = depth[current] + 1
                queue.append(nxt)
    depth.pop(start)
    return depth


def changed_files(root: Path, base: str) -> list[str]:
    tracked = git(root, "diff", "--name-only", "--relative", base)
    if tracked is None:
        sys.exit(f"error: 'git diff {base}' failed in {root}. Is it a git repository, and does {base} exist?")
    return sorted(set(tracked.splitlines()) | set((git(root, "ls-files", "-o", "--exclude-standard") or "").splitlines()))


def report(root: Path, args: argparse.Namespace) -> tuple[dict, bool]:
    data = analyse(root)
    result: dict = {"root": str(root), "files_scanned": len(data["files"]), "problems": data["problems"], "impact": [], "regressions": []}
    targets = [os.path.relpath(Path(t).resolve() if Path(t).exists() else root / t, root) for t in args.file]
    if args.changed:
        targets += changed_files(root, args.changed)
    for f in dict.fromkeys(targets):
        if f not in data["dependents"]:
            result["impact"].append({"file": f, "note": "not a Python/JS/TS source in this repo (deleted, ignored or another language)"})
            continue
        depth = reach(data["dependents"], f)
        result["impact"].append({
            "file": f,
            "direct": sorted(d for d, n in depth.items() if n == 1 and not TEST_RE.search(d)),
            "indirect": sorted(d for d, n in depth.items() if n > 1 and not TEST_RE.search(d)),
            "tests": sorted(d for d in depth if TEST_RE.search(d)),
        })
        if args.changed:
            before = git(root, "show", f"{args.changed}:./{f}")
            old = functions_of(f, before) if before else {}
            for name, (line, score) in data["functions"][f].items():
                was = old.get(name, (0, 0))[1]
                if score > args.max_complexity and score > was:
                    result["regressions"].append({"file": f, "function": name, "line": line, "before": was, "after": score})
    if not targets:
        ranked = sorted(((len(reach(data["dependents"], f)), len(data["dependents"][f]), f) for f in data["files"]), reverse=True)
        result["hubs"] = [{"file": f, "total": t, "direct": d} for t, d, f in ranked[:10] if t]
        hot = [(s, f, n, line) for f, fns in data["functions"].items() for n, (line, s) in fns.items() if s > args.max_complexity]
        result["complex"] = [{"file": f, "function": n, "line": line, "complexity": s} for s, f, n, line in sorted(hot, reverse=True)[:10]]
    scope = set(targets) if targets else set(data["files"])
    broken = {f: p for f, p in data["problems"].items() if f in scope or any("resolve" in x or "import" in x for x in p)}
    return result, bool(broken or result["regressions"])


def listing(items: list[str], limit: int = 12) -> str:
    return "none found" if not items else ", ".join(f"`{i}`" for i in items[:limit]) + (f" and {len(items) - limit} more" if len(items) > limit else "")


def markdown(result: dict) -> str:
    lines = [f"Scanned {result['files_scanned']} source files in `{result['root']}`."]
    for item in result["impact"]:
        lines += ["", f"## {item['file']}"]
        if "note" in item:
            lines.append(item["note"])
            continue
        lines += [f"- Direct dependents ({len(item['direct'])}): {listing(item['direct'])}",
                  f"- Indirect ({len(item['indirect'])}): {listing(item['indirect'])}",
                  f"- Tests that reach it ({len(item['tests'])}): {listing(item['tests'])}"]
    if result.get("hubs"):
        lines += ["", "## Most depended-on files (direct / total)"] + [f"- `{h['file']}`: {h['direct']} / {h['total']}" for h in result["hubs"]]
    if result.get("complex"):
        lines += ["", "## Functions above the complexity limit"] + [f"- `{c['file']}:{c['line']}` {c['function']}: {c['complexity']}" for c in result["complex"]]
    if result["regressions"]:
        lines += ["", "## Complexity crossed the limit in this change"] + [f"- `{r['file']}:{r['line']}` {r['function']}: {r['before']} -> {r['after']}" for r in result["regressions"]]
    if result["problems"]:
        lines += ["", "## Broken imports or syntax errors"] + [f"- `{f}`: {p}" for f, ps in result["problems"].items() for p in ps]
    lines += ["", "Static view only: dynamic imports, dependency injection, HTTP routes, SQL and config strings are invisible here. Search the changed names as text too."]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("target", help="repository folder")
    parser.add_argument("--file", action="append", default=[], help="file you are about to change (repeatable)")
    parser.add_argument("--changed", nargs="?", const="HEAD", help="analyse files changed since BASE (default HEAD)")
    parser.add_argument("--max-complexity", type=int, default=12)
    parser.add_argument("--format", choices=["markdown", "json"], default="markdown")
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()
    root = Path(args.target).resolve()
    if not root.is_dir():
        print(f"error: not a folder: {root}", file=sys.stderr)
        return 2
    result, failed = report(root, args)
    print(json.dumps(result, indent=2, ensure_ascii=False) if args.format == "json" else markdown(result))
    return 1 if args.strict and failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
