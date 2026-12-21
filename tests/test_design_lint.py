"""Unit tests for core/tools/design_lint.py."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
DESIGN_LINT = REPO_ROOT / "core" / "tools" / "design_lint.py"


def _write_text(path: Path, text: str, *, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding=encoding, newline="\n") as handle:
        handle.write(text)


def _run_lint(*args: str, use_s: bool = False) -> subprocess.CompletedProcess[bytes]:
    cmd = [sys.executable]
    if use_s:
        cmd.append("-S")
    cmd.extend([str(DESIGN_LINT), *args])
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


class DesignLintTests(unittest.TestCase):
    def test_detects_all_eleven_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_text(
                root / "Slop.tsx",
                """export function Slop() {
  return (
    <div className="bg-gradient-to-r from-purple-600 to-indigo-500 border-l-4 rounded-xl transition-all">
      <div className="text-xs uppercase tracking-widest">OVERVIEW</div>
      <h1 className="bg-clip-text text-transparent">Title</h1>
      <button className="outline-none">🚀 시작하기 →</button>
      <p>Fast · Simple · Smart</p>
    </div>
  );
}
""",
            )
            _write_text(
                root / "slop.css",
                """.hero {
  background: radial-gradient(circle, #7c3aed 0%, transparent 70%);
  box-shadow: 0 0 24px rgba(139, 92, 246, 0.7);
  border-left: 4px solid #7c3aed;
  border-radius: 12px;
  transition: all 0.2s ease;
}
.plain-input:focus {
  outline: none;
}
.eyebrow {
  text-transform: uppercase;
  letter-spacing: 0.14em;
}
""",
            )

            proc = _run_lint("--project", str(root), "--json", use_s=True)
            self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode("utf-8", errors="replace"))
            data = json.loads(proc.stdout.decode("utf-8"))
            found_rules = set(data["summary"]["by_rule"].keys())
            expected_rules = {
                "transition-all",
                "gradient-text",
                "purple-gradient",
                "neon-glow",
                "decorative-radial",
                "uppercase-eyebrow",
                "emoji-as-icon",
                "outline-none-no-focus",
                "button-arrow",
                "middledot-chain",
                "card-side-stripe",
            }
            self.assertEqual(found_rules, expected_rules)

            # Default mode is warning-only (exit 0); --strict exits 1.
            proc_strict = _run_lint("--project", str(root), "--strict")
            self.assertEqual(proc_strict.returncode, 1)
            self.assertIn("Slop.tsx:", proc_strict.stdout.decode("utf-8"))

    def test_clean_ui_produces_zero_findings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_text(
                root / "Clean.tsx",
                """export function Clean() {
  return (
    <section className="rounded-lg border border-slate-200 bg-white p-6">
      <h2 className="text-lg font-semibold">대시보드</h2>
      <p className="text-sm">항목 4개 · 2026년</p>
      <button className="outline-none focus-visible:ring-2 px-3 py-1">저장</button>
    </section>
  );
}
""",
            )
            _write_text(
                root / "clean.css",
                """/* transition: all; radial-gradient(circle, purple, transparent); */
.card {
  background: #FFFFFF;
  font-family: Inter, monospace;
  border: 1px solid #E2E5EA;
  border-left: 1px solid #E2E5EA;
  border-radius: 8px;
  box-shadow: 0 2px 12px rgba(15, 23, 42, 0.08);
  transition: opacity 150ms ease, background-color 150ms ease;
}
.btn:focus {
  outline: none;
  box-shadow: 0 0 0 2px #1D4ED8;
}
""",
            )

            proc = _run_lint("--project", str(root), "--strict", "--json")
            self.assertEqual(proc.returncode, 0, msg=proc.stdout.decode("utf-8"))
            data = json.loads(proc.stdout.decode("utf-8"))
            self.assertEqual(data["summary"]["finding_count"], 0)

    def test_utf8_bom_and_policy_exceptions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            policy_path = root / ".vibe-core-41" / "policy.json"
            policy_path.parent.mkdir(parents=True)
            policy_path.write_text(
                json.dumps(
                    {
                        "design_lint": {
                            "ignore_rules": ["button-arrow"],
                            "ignore_paths": ["legacy/**"],
                        }
                    }
                ),
                encoding="utf-8-sig",
            )
            self.assertTrue(policy_path.read_bytes().startswith(b"\xef\xbb\xbf"))

            _write_text(
                root / "legacy" / "Old.tsx",
                "<button className='transition-all'>🚀 이동 →</button>\n",
                encoding="utf-8-sig",
            )
            _write_text(
                root / "src" / "New.tsx",
                "<button className='transition-all'>계속 →</button>\n",
                encoding="utf-8-sig",
            )

            proc = _run_lint("--project", str(root), "--json", use_s=True)
            self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode("utf-8", errors="replace"))
            data = json.loads(proc.stdout.decode("utf-8"))
            self.assertEqual(data["scanned_files"], 1)
            self.assertEqual(
                [(f["path"], f["rule"]) for f in data["findings"]],
                [("src/New.tsx", "transition-all")],
            )

    def test_baseline_suppresses_existing_and_reports_new(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ui_file = root / "App.tsx"
            _write_text(ui_file, "<div className='transition-all'>a</div>\n")

            baseline = root / ".vibe-core-41" / "design-lint-baseline.json"
            proc_write = _run_lint("--project", str(root), "--write-baseline", str(baseline))
            self.assertEqual(proc_write.returncode, 0, msg=proc_write.stderr.decode("utf-8"))
            self.assertTrue(baseline.is_file())
            self.assertFalse(baseline.read_bytes().startswith(b"\xef\xbb\xbf"))

            proc_clean = _run_lint(
                "--project", str(root), "--baseline", str(baseline), "--strict"
            )
            self.assertEqual(proc_clean.returncode, 0, msg=proc_clean.stdout.decode("utf-8"))

            # Adding a new warning is reported even when old one is baselined.
            _write_text(
                ui_file,
                "<div className='transition-all'>a</div>\n<button>이동 →</button>\n",
            )
            proc_new = _run_lint(
                "--project", str(root), "--baseline", str(baseline), "--strict", "--json"
            )
            self.assertEqual(proc_new.returncode, 1)
            data = json.loads(proc_new.stdout.decode("utf-8"))
            self.assertEqual([f["rule"] for f in data["findings"]], ["button-arrow"])

    def test_changed_only_scans_git_dirty_ui_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init"], cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(root), check=True)
            subprocess.run(["git", "config", "user.name", "Tester"], cwd=str(root), check=True)

            _write_text(root / "Existing.tsx", "<button>기존 →</button>\n")
            subprocess.run(["git", "add", "."], cwd=str(root), check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=str(root), stdout=subprocess.PIPE, check=True)

            # New untracked file with a warning; committed Existing.tsx is untouched.
            _write_text(root / "Added.tsx", "<div className='transition-all'>new</div>\n")

            proc = _run_lint("--project", str(root), "--changed", "--json")
            self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode("utf-8", errors="replace"))
            data = json.loads(proc.stdout.decode("utf-8"))
            self.assertEqual(data["scanned_files"], 1)
            self.assertEqual(
                [(f["path"], f["rule"]) for f in data["findings"]],
                [("Added.tsx", "transition-all")],
            )


if __name__ == "__main__":
    unittest.main()
