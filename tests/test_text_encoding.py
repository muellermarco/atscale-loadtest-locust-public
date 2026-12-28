"""Every text file the scripts read or write names its encoding.

Purpose
    Without an explicit encoding, Python on Windows uses the ANSI code page
    (cp1252). Reports then show replacement characters for an en dash, a
    character outside cp1252 (e.g. ≥) crashes the write, and query text with
    umlauts reaches AtScale with the wrong bytes. This test finds every
    open(), Path.open(), read_text() and write_text() call in text mode
    without encoding= in scripts/ and deploy/.

Run
    python3 -m unittest tests.test_text_encoding
"""
from __future__ import annotations

import ast
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
MODES = {"r", "w", "a", "x", "r+", "w+", "a+", "rt", "wt", "at"}


def _mode(call: ast.Call, position: int) -> str | None:
    for kw in call.keywords:
        if kw.arg == "mode" and isinstance(kw.value, ast.Constant):
            return kw.value.value
    if len(call.args) > position and isinstance(call.args[position], ast.Constant) and isinstance(call.args[position].value, str):
        return call.args[position].value
    return None


def text_io_without_encoding(tree: ast.AST) -> list[int]:
    """Line numbers of text-mode file calls without encoding=."""
    lines = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or any(kw.arg == "encoding" for kw in node.keywords):
            continue
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in ("read_text", "write_text"):
            lines.append(node.lineno)
        elif isinstance(func, ast.Attribute) and func.attr == "open":
            mode = _mode(node, 0)
            # Path.open() / Path.open("w"); other .open(name) calls (zipfile, tarfile) pass a file name first.
            if (not node.args and mode is None) or (mode in MODES):
                lines.append(node.lineno)
        elif isinstance(func, ast.Name) and func.id == "open":
            mode = _mode(node, 1)
            if mode is None or "b" not in mode:
                lines.append(node.lineno)
    return sorted(lines)


class TextEncodingTest(unittest.TestCase):
    def test_scripts_name_the_encoding(self):
        problems = []
        for path in sorted([*REPO.glob("scripts/**/*.py"), *REPO.glob("deploy/**/*.py")]):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            problems += [f"{path.relative_to(REPO)}:{line}" for line in text_io_without_encoding(tree)]
        self.assertEqual(problems, [], "text file calls without encoding=: " + ", ".join(problems))

    def test_detector_catches_and_allows(self):
        code = ("p.read_text()\np.write_text('x')\np.open()\np.open('w')\nopen('f')\n"
                "p.read_text(encoding='utf-8')\np.open('rb')\nopen('f', 'wb')\nzf.open('member.json')\n")
        self.assertEqual(text_io_without_encoding(ast.parse(code)), [1, 2, 3, 4, 5])


if __name__ == "__main__":
    unittest.main()
