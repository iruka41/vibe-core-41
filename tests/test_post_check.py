"""Unit tests for core/hooks/post_check.py."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
POST_CHECK = REPO_ROOT / "core" / "hooks" / "post_check.py"


def _write_text(path: Path, text: str, *, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding=encoding, newline="\n") as handle:
        handle.write(text)


def _write_policy(project_root: Path, data: dict) -> None:
    _write_text(
        project_root / ".vibe-core-41" / "policy.json",
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
    )


class PostCheckTests(unittest.TestCase):
    def _run_cli(
        self,
        raw_input: str | bytes,
        *,
        harness: str | None = None,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        cmd = [sys.executable, "-S", str(POST_CHECK)]
        if harness is not None:
            cmd.extend(["--harness", harness])
        data = raw_input if isinstance(raw_input, bytes) else raw_input.encode("utf-8")
        return subprocess.run(
            cmd,
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(cwd) if cwd is not None else None,
            env=env,
            check=False,
        )

    def _parse_json_stdout(self, proc: subprocess.CompletedProcess[bytes]) -> dict:
        self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode("utf-8", errors="replace"))
        self.assertFalse(proc.stdout.startswith(b"\xef\xbb\xbf"))
        text = proc.stdout.decode("utf-8")
        lines = text.splitlines()
        self.assertEqual(len(lines), 1, msg=f"Expected 1-line JSON stdout, got: {text!r}")
        return json.loads(lines[0])

    def test_python_syntax_error_and_valid_python(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            broken = root / "broken.py"
            valid = root / "valid.py"
            _write_text(broken, "def foo(:\n")
            _write_text(valid, "def foo() -> int:\n    return 1\n")

            proc_bad = self._run_cli(json.dumps({"cwd": str(root), "file_path": "broken.py"}))
            out_bad = self._parse_json_stdout(proc_bad)
            msg = out_bad["overwriteResult"]
            self.assertIn("[vibe-core-41 post-check] broken.py", msg)
            self.assertIn("Python syntax error", msg)
            self.assertIn("line 1", msg)
            self.assertFalse((root / "__pycache__").exists())
            self.assertEqual(list(root.rglob("*.pyc")), [])

            proc_ok = self._run_cli(json.dumps({"cwd": str(root), "file_path": "valid.py"}))
            self.assertEqual(self._parse_json_stdout(proc_ok), {})

    def test_json_syntax_error_and_utf8_bom_valid_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            broken = root / "broken.json"
            valid_bom = root / "valid.json"
            _write_text(broken, '{\n  "a": 1\n  "b": 2\n}\n')
            _write_text(valid_bom, '{\n  "ok": true\n}\n', encoding="utf-8-sig")
            self.assertTrue(valid_bom.read_bytes().startswith(b"\xef\xbb\xbf"))

            proc_bad = self._run_cli(json.dumps({"cwd": str(root), "file_path": "broken.json"}))
            out_bad = self._parse_json_stdout(proc_bad)
            msg = out_bad["overwriteResult"]
            self.assertIn("[vibe-core-41 post-check] broken.json", msg)
            self.assertIn("JSON syntax error", msg)
            self.assertRegex(msg, r"line 3, col 3:")

            proc_ok = self._run_cli(json.dumps({"cwd": str(root), "file_path": "valid.json"}))
            self.assertEqual(self._parse_json_stdout(proc_ok), {})

    def test_line_count_limit_and_policy_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            at_limit = root / "exact700.ts"
            over_limit = root / "over701.ts"
            long_md = root / "notes.md"
            _write_text(at_limit, "".join(f"const v{i} = {i};\n" for i in range(700)))
            _write_text(over_limit, "".join(f"const v{i} = {i};\n" for i in range(701)))
            _write_text(long_md, "".join(f"line {i}\n" for i in range(750)))

            proc_700 = self._run_cli(json.dumps({"cwd": str(root), "file_path": "exact700.ts"}))
            self.assertEqual(self._parse_json_stdout(proc_700), {})

            proc_701 = self._run_cli(json.dumps({"cwd": str(root), "file_path": "over701.ts"}))
            msg_701 = self._parse_json_stdout(proc_701)["overwriteResult"]
            self.assertIn("701 lines", msg_701)
            self.assertIn("limit: 700", msg_701)

            proc_md = self._run_cli(json.dumps({"cwd": str(root), "file_path": "notes.md"}))
            self.assertEqual(self._parse_json_stdout(proc_md), {})

            _write_policy(root, {"post_check": {"max_lines": 500}})
            proc_custom = self._run_cli(json.dumps({"cwd": str(root), "file_path": "exact700.ts"}))
            msg_custom = self._parse_json_stdout(proc_custom)["overwriteResult"]
            self.assertIn("700 lines", msg_custom)
            self.assertIn("limit: 500", msg_custom)

            broken_py = root / "broken.py"
            _write_text(broken_py, "def x(:\n" + ("# pad\n" * 710))
            _write_policy(root, {"post_check": {"enabled": False}})
            proc_disabled = self._run_cli(json.dumps({"cwd": str(root), "file_path": "broken.py"}))
            self.assertEqual(self._parse_json_stdout(proc_disabled), {})

    def test_secret_detection_masks_raw_values(self) -> None:
        # Assemble synthetic tokens dynamically so repository scanners ignore test fixtures.
        aws_key = "AKIA" + "Q2W3E4R5" + "T6Y7U3K5"
        ghp_tok = "ghp_" + "9xK2mP7qR4tV" + "8wN3bC6dF5gH" + "2jL9nQ4sW7zA"
        gh_pat = "github_pat_" + "".join(
            [
                "9xK2mP7qR4", "tV8wN3bC6d", "F5gH2jL9nQ", "4sW7zA1pB3",
                "cD5eF7gH9j", "K2mN4pQ6rS", "8tU1vW3xY5", "zA7bC9dE2f", "G4",
            ]
        )
        slack_tok = "xoxb-" + "918273645-" + "5647382910-" + "k9M2pQ7rT4vX8zB3nL6w"
        google_key = "AIza" + "SyB9xK2mP7q" + "R4tV8wN3bC6d" + "F5gH2jL9nQ4s"
        openai_key = "sk-proj-" + "9xK2mP7qR4tV" + "T3BlbkFJ" + "8wN3bC6dF5gH"
        anthropic_key = "sk-ant-" + "api03-" + "9xK2mP7qR4tV8wN3bC6dF5gH"
        stripe_key = "sk_live_" + "9xK2mP7qR4tV" + "8wN3bC6dF5gH2jL9"
        hf_tok = "hf_" + "9xK2mP7qR4tV8wN3" + "bC6dF5gH2jL9nQ4s"
        pk_header = "-----BEGIN " + "RSA PRIVATE" + " KEY-----"

        cases = (
            ("aws", aws_key, "AWS Access Key", "AKIA***"),
            ("ghp", ghp_tok, "GitHub Token", "ghp_***"),
            ("github_pat", gh_pat, "GitHub Token", "gith***"),
            ("slack", slack_tok, "Slack Token", "xoxb***"),
            ("google", google_key, "Google API Key", "AIza***"),
            ("openai", openai_key, "OpenAI API Key", "sk-p***"),
            ("anthropic", anthropic_key, "Anthropic API Key", "sk-a***"),
            ("stripe", stripe_key, "Stripe Live Key", "sk_l***"),
            ("huggingface", hf_tok, "HuggingFace Token", "hf_9***"),
            ("private_key", pk_header, "Private Key", "-----***"),
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, secret, expected_label, expected_mask in cases:
                with self.subTest(kind=name):
                    target = root / f"cfg_{name}.py"
                    _write_text(target, f'header = "ok"\nVALUE = "{secret}"\n')
                    proc = self._run_cli(json.dumps({"cwd": str(root), "file_path": target.name}))
                    raw_stdout = proc.stdout.decode("utf-8")
                    self.assertNotIn(secret, raw_stdout)
                    msg = self._parse_json_stdout(proc)["overwriteResult"]
                    self.assertIn(expected_label, msg)
                    self.assertIn("line 2", msg)
                    self.assertIn(expected_mask, msg)

    def test_secret_false_positive_skips(self) -> None:
        aws_key = "AKIA" + "Q2W3E4R5" + "T6Y7U3K5"
        low_entropy = "ghp_" + ("AbCd" * 9)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Test/fixture paths skip secret scan, while syntax check still runs.
            for rel in ("tests/helper.py", "__tests__/auth.ts", "fixtures/creds.txt"):
                _write_text(root / rel, f'TOKEN = "{aws_key}"\n')
                proc = self._run_cli(json.dumps({"cwd": str(root), "file_path": rel}))
                self.assertEqual(self._parse_json_stdout(proc), {}, msg=rel)

            broken_test = root / "tests" / "bad.py"
            _write_text(broken_test, f'TOKEN = "{aws_key}"\ndef oops(:\n')
            proc_bad_test = self._run_cli(json.dumps({"cwd": str(root), "file_path": "tests/bad.py"}))
            msg_bad_test = self._parse_json_stdout(proc_bad_test)["overwriteResult"]
            self.assertIn("Python syntax error", msg_bad_test)
            self.assertNotIn("AWS Access Key", msg_bad_test)

            # Template env filenames skip secret scan.
            for env_name in (".env.example", ".env.sample", ".env.template"):
                _write_text(root / env_name, f"AWS_KEY={aws_key}\n")
                proc = self._run_cli(json.dumps({"cwd": str(root), "file_path": env_name}))
                self.assertEqual(self._parse_json_stdout(proc), {}, msg=env_name)

            # Placeholder substrings, template/env references, and low-entropy tokens are skipped.
            safe_lines = [
                f'A = "{aws_key}_EXAMPLE"',
                f'B = "placeholder-{aws_key}"',
                f'C = "dummy-{aws_key}"',
                f'D = "{aws_key}-123456"',
                'E = "${' + aws_key + '}"',
                'F = "$' + aws_key + '"',
                'G = "%' + aws_key + '%"',
                'H = "{{' + aws_key + '}}"',
                'I = "<' + aws_key + '>"',
                f'J = "{low_entropy}"',
            ]
            _write_text(root / "safe.py", "\n".join(safe_lines) + "\n")
            proc_safe = self._run_cli(json.dumps({"cwd": str(root), "file_path": "safe.py"}))
            self.assertEqual(self._parse_json_stdout(proc_safe), {})

    def test_fast_skip_conditions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            broken = root / "broken.py"
            _write_text(broken, "def bad(:\n")

            # Non-empty error skips immediately.
            proc_err = self._run_cli(
                json.dumps({"cwd": str(root), "file_path": "broken.py", "error": "write failed"})
            )
            self.assertEqual(self._parse_json_stdout(proc_err), {})

            # Non-existent file and directory path skip.
            proc_missing = self._run_cli(json.dumps({"cwd": str(root), "file_path": "missing.py"}))
            self.assertEqual(self._parse_json_stdout(proc_missing), {})
            subdir = root / "folder"
            subdir.mkdir()
            proc_dir = self._run_cli(json.dumps({"cwd": str(root), "file_path": "folder"}))
            self.assertEqual(self._parse_json_stdout(proc_dir), {})

            # > 1MiB file skips.
            huge = root / "huge.py"
            with huge.open("wb") as handle:
                handle.write(b"def bad(:\n" + (b"x" * 1_048_577))
            proc_huge = self._run_cli(json.dumps({"cwd": str(root), "file_path": "huge.py"}))
            self.assertEqual(self._parse_json_stdout(proc_huge), {})

            # Binary file containing NUL byte in first 8KB skips.
            binary = root / "bin.py"
            with binary.open("wb") as handle:
                handle.write(b"def bad(:\n\x00binary")
            proc_bin = self._run_cli(json.dumps({"cwd": str(root), "file_path": "bin.py"}))
            self.assertEqual(self._parse_json_stdout(proc_bin), {})

            # Skipped extensions, lockfiles, and minified bundles.
            skipped_names = (
                "img.png",
                "deps.lock",
                "package-lock.json",
                "pnpm-lock.yaml",
                "Cargo.lock",
                "app.min.js",
                "app.min.css",
            )
            for name in skipped_names:
                with self.subTest(filename=name):
                    target = root / name
                    _write_text(target, "{invalid-json-and-code")
                    proc = self._run_cli(json.dumps({"cwd": str(root), "file_path": name}))
                    self.assertEqual(self._parse_json_stdout(proc), {})

    def test_path_extraction_and_relative_resolution_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            dirs = {key: base / key for key in ("cwd_dir", "ws_dir", "roots_dir", "env_dir")}
            for d in dirs.values():
                _write_text(d / "broken.py", "def broken(:\n")

            # Priority: cwd > workspacePaths[0] > workspace_roots[0] > CURSOR_PROJECT_DIR.
            env = dict(os.environ)
            env["CURSOR_PROJECT_DIR"] = str(dirs["env_dir"])

            cases = (
                (
                    "cwd_wins",
                    {
                        "cwd": str(dirs["cwd_dir"]),
                        "workspacePaths": [str(dirs["ws_dir"])],
                        "workspace_roots": [str(dirs["roots_dir"])],
                        "file_path": "broken.py",
                    },
                ),
                (
                    "workspacePaths_wins",
                    {
                        "workspacePaths": [str(dirs["ws_dir"])],
                        "workspace_roots": [str(dirs["roots_dir"])],
                        "tool_input": {"target_file": "broken.py"},
                    },
                ),
                (
                    "workspace_roots_wins",
                    {
                        "workspace_roots": [str(dirs["roots_dir"])],
                        "tool_input": {"notebook_path": "broken.py"},
                    },
                ),
                (
                    "env_wins",
                    {"toolCall": {"args": {"TargetFile": "broken.py"}}},
                ),
                (
                    "toolCall_AbsolutePath",
                    {"toolCall": {"args": {"AbsolutePath": str(dirs["cwd_dir"] / "broken.py")}}},
                ),
                (
                    "top_level_path",
                    {"cwd": str(dirs["cwd_dir"]), "path": "broken.py"},
                ),
            )
            for label, payload in cases:
                with self.subTest(case=label):
                    proc = self._run_cli(json.dumps(payload), cwd=base, env=env)
                    msg = self._parse_json_stdout(proc)["overwriteResult"]
                    self.assertIn("Python syntax error", msg)

    def test_harness_outputs_and_malformed_stdin_fail_open(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            broken = root / "broken.py"
            valid = root / "valid.py"
            _write_text(broken, "def bad(:\n")
            _write_text(valid, "x = 1\n")

            # Antigravity preserves non-empty result and appends warning_block.
            proc_ag_keep = self._run_cli(
                json.dumps({"cwd": str(root), "file_path": "broken.py", "result": "Saved OK.\n"})
            )
            out_ag_keep = self._parse_json_stdout(proc_ag_keep)
            self.assertTrue(
                out_ag_keep["overwriteResult"].startswith("Saved OK.\n\n[vibe-core-41 post-check] broken.py\n")
            )

            # Antigravity with empty result emits warning_block directly.
            proc_ag_empty = self._run_cli(
                json.dumps({"cwd": str(root), "file_path": "broken.py", "result": ""})
            )
            out_ag_empty = self._parse_json_stdout(proc_ag_empty)
            self.assertTrue(
                out_ag_empty["overwriteResult"].startswith("[vibe-core-41 post-check] broken.py\n")
            )

            # Grok Build emits additional_context on warning and {} when clean.
            proc_grok_warn = self._run_cli(
                json.dumps({"cwd": str(root), "file_path": "broken.py"}),
                harness="grok-build",
            )
            out_grok_warn = self._parse_json_stdout(proc_grok_warn)
            self.assertIn("additional_context", out_grok_warn)
            self.assertIn("[vibe-core-41 post-check] broken.py", out_grok_warn["additional_context"])

            proc_grok_ok = self._run_cli(
                json.dumps({"cwd": str(root), "file_path": "valid.py"}),
                harness="grok-build",
            )
            self.assertEqual(self._parse_json_stdout(proc_grok_ok), {})

            # Portable (auto via hook_event_name and explicit): empty stdout on clean, additional_context on warning.
            proc_port_ok = self._run_cli(
                json.dumps(
                    {
                        "hook_event_name": "post_tool_use",
                        "cwd": str(root),
                        "file_path": "valid.py",
                    }
                )
            )
            self.assertEqual(proc_port_ok.returncode, 0)
            self.assertEqual(proc_port_ok.stdout, b"")

            proc_port_warn = self._run_cli(
                json.dumps(
                    {
                        "hook_event_name": "post_tool_use",
                        "cwd": str(root),
                        "file_path": "broken.py",
                    }
                )
            )
            out_port_warn = self._parse_json_stdout(proc_port_warn)
            self.assertIn("[vibe-core-41 post-check] broken.py", out_port_warn["additional_context"])

            proc_port_explicit_ok = self._run_cli(
                json.dumps({"cwd": str(root), "file_path": "valid.py"}),
                harness="portable",
            )
            self.assertEqual(proc_port_explicit_ok.returncode, 0)
            self.assertEqual(proc_port_explicit_ok.stdout, b"")

            # Empty, malformed, and non-object stdin fail open with exit 0.
            for bad_input in ("", "{broken-json", '["not-an-object"]'):
                with self.subTest(bad_input=bad_input):
                    proc_ag = self._run_cli(bad_input)
                    self.assertEqual(self._parse_json_stdout(proc_ag), {})
                    proc_gb = self._run_cli(bad_input, harness="grok-build")
                    self.assertEqual(self._parse_json_stdout(proc_gb), {})
                    proc_pt = self._run_cli(bad_input, harness="portable")
                    self.assertEqual(proc_pt.returncode, 0)
                    self.assertEqual(proc_pt.stdout, b"")

    def test_run_hook_wrapper_executes_post_check_cross_platform(self) -> None:
        cmd = "./core/hooks/run-hook.cmd ./core/hooks/post_check.py --harness grok-build"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_text(root / "broken.py", "def oops(:\n")
            _write_text(root / "clean.py", "x = 1\n")

            if sys.platform == "win32":
                argv = ["powershell.exe", "-NoProfile", "-Command", cmd]
            else:
                argv = ["sh", "-c", cmd]

            proc_warn = subprocess.run(
                argv,
                input=json.dumps({"cwd": str(root), "file_path": "broken.py"}).encode("utf-8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(REPO_ROOT),
                check=False,
            )
            out_warn = self._parse_json_stdout(proc_warn)
            self.assertIn("[vibe-core-41 post-check] broken.py", out_warn["additional_context"])

            proc_ok = subprocess.run(
                argv,
                input=json.dumps({"cwd": str(root), "file_path": "clean.py"}).encode("utf-8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(REPO_ROOT),
                check=False,
            )
            self.assertEqual(self._parse_json_stdout(proc_ok), {})


if __name__ == "__main__":
    unittest.main()
