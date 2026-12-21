"""Repository-wide naming consistency checks for vibe-core-41."""

from __future__ import annotations

from pathlib import Path
import re
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent

# Build tokens dynamically so this test file does not trigger its own audit.
_HYPHEN = "vibe-" + "core"
_UNDER = "vibe_" + "core"

FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("legacy meta dir (.vibe" + "-core)", re.compile(r"\." + _HYPHEN + r'(?=/|["\'])')),
    ("legacy protected file", re.compile(r"\." + _HYPHEN + r"-protected\.txt")),
    ("legacy update/version id", re.compile(_UNDER + r"_(?:update|version)")),
    ("legacy hook key", re.compile(_HYPHEN + r"-guard")),
    ("legacy HTML marker", re.compile(r"<!--\s*" + _HYPHEN + r":")),
    ("legacy skill name", re.compile(_HYPHEN + r"-(?:ping|update)\b")),
    ("legacy log prefix", re.compile(r"\[" + _HYPHEN + r"(?:\s|-update\])")),
)

EXCLUDED_DIRS = frozenset({".git", "__pycache__"})
EXCLUDED_FILES = frozenset({"CHANGELOG.md"})


def _iter_repo_text_files() -> list[Path]:
    result: list[Path] = []
    for path in sorted(REPO_ROOT.rglob("*")):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(REPO_ROOT).parts
        if any(part in EXCLUDED_DIRS for part in rel_parts):
            continue
        if path.relative_to(REPO_ROOT).as_posix() in EXCLUDED_FILES:
            continue
        result.append(path)
    return result


class NamingConsistencyTests(unittest.TestCase):
    def test_no_legacy_identifiers_remain_in_repo(self) -> None:
        violations: list[str] = []
        for path in _iter_repo_text_files():
            rel = path.relative_to(REPO_ROOT).as_posix()
            text = path.read_text(encoding="utf-8-sig")
            for lineno, line in enumerate(text.splitlines(), start=1):
                for label, pattern in FORBIDDEN_PATTERNS:
                    match = pattern.search(line)
                    if match is not None:
                        violations.append(f"{rel}:{lineno} [{label}] {match.group(0)!r}")
        self.assertEqual(violations, [], msg="\n".join(violations))

    def test_expected_renamed_skills_and_tools_exist(self) -> None:
        skills_dir = REPO_ROOT / "core" / "skills"
        expected_skills = (
            "vibe-core-41-code-map",
            "vibe-core-41-design-lint",
            "vibe-core-41-ping",
            "vibe-core-41-update",
        )
        actual_skills = sorted(p.name for p in skills_dir.iterdir() if p.is_dir())
        self.assertEqual(actual_skills, sorted(expected_skills))

        for skill_name in expected_skills:
            skill_md = skills_dir / skill_name / "SKILL.md"
            self.assertTrue(skill_md.is_file(), msg=str(skill_md))
            text = skill_md.read_text(encoding="utf-8-sig")
            self.assertIn(f"name: {skill_name}\n", text, msg=str(skill_md))

        tools_dir = REPO_ROOT / "core" / "tools"
        self.assertTrue((tools_dir / "vibe_core_41_update.py").is_file())
        self.assertFalse((tools_dir / (_UNDER + "_update.py")).exists())

        tests_dir = REPO_ROOT / "tests"
        self.assertTrue((tests_dir / "test_vibe_core_41_update.py").is_file())
        self.assertFalse((tests_dir / ("test_" + _UNDER + "_update.py")).exists())


if __name__ == "__main__":
    unittest.main()
