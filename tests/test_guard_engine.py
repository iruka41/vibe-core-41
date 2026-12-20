"""Unit tests for core/hooks/guard_engine.py."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
GUARD_ENGINE = REPO_ROOT / "core" / "hooks" / "guard_engine.py"


def _load_guard_module():
    spec = importlib.util.spec_from_file_location("guard_engine", GUARD_ENGINE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


guard = _load_guard_module()


class GuardEngineTests(unittest.TestCase):
    def _run_cli(
        self,
        raw_input: str,
        *,
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            [sys.executable, "-S", str(GUARD_ENGINE)],
            input=raw_input.encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(cwd) if cwd is not None else None,
            check=False,
        )

    def _parse_single_line_output(self, proc: subprocess.CompletedProcess[bytes]) -> dict[str, str]:
        self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode("utf-8", errors="replace"))
        stdout_text = proc.stdout.decode("utf-8")
        lines = stdout_text.splitlines()
        self.assertEqual(len(lines), 1, msg=f"Expected 1-line stdout, got: {stdout_text!r}")
        data = json.loads(lines[0])
        self.assertEqual(set(data.keys()), {"decision", "reason"})
        return data

    def test_builtin_protected_file_deny(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = [
                ("write_file", ".vibe-core-protected.txt"),
                ("edit_file", ".vibe-core-protected.txt"),
                ("write_file", r"C:\repo\dir\..\.vibe-core-protected.txt"),
                ("edit_file", "/workspace/project/.vibe-core-protected.txt"),
                ("write_file", "sub/../.vibe-core-protected.txt"),
            ]
            for tool_name, target_path in cases:
                with self.subTest(tool=tool_name, path=target_path):
                    payload = {
                        "workspacePaths": [str(root)],
                        "toolCall": {"name": tool_name, "args": {"Path": target_path}},
                    }
                    result = guard.evaluate_tool_call(payload)
                    self.assertEqual(result["decision"], "deny")

    def test_builtin_git_push_force_ask(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            commands = [
                "git push",
                "git push origin main",
                "git -C repo push --force",
                "git status; git push",
            ]
            for cmd in commands:
                with self.subTest(cmd=cmd):
                    payload = {
                        "workspacePaths": [str(root)],
                        "toolCall": {"name": "run_command", "args": {"CommandLine": cmd}},
                    }
                    result = guard.evaluate_tool_call(payload)
                    self.assertEqual(result["decision"], "force_ask")

    def test_normal_files_and_safe_commands_allow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = [
                ("write_file", {"Path": "README.md"}),
                ("edit_file", {"Path": "src/app.py"}),
                ("run_command", {"CommandLine": "git status"}),
                ("run_command", {"CommandLine": 'git commit -m "push fix"'}),
                ("run_command", {"CommandLine": "git pull origin main"}),
                ("run_command", {"CommandLine": "python -m unittest"}),
            ]
            for tool_name, args in cases:
                with self.subTest(tool=tool_name, args=args):
                    payload = {
                        "workspacePaths": [str(root)],
                        "toolCall": {"name": tool_name, "args": args},
                    }
                    result = guard.evaluate_tool_call(payload)
                    self.assertEqual(result["decision"], "allow")

    def test_policy_json_dynamic_merge_workspace_and_agents_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            policy_dir = root / ".vibe-core"
            policy_dir.mkdir(parents=True)
            (policy_dir / "policy.json").write_text(
                json.dumps(
                    {
                        "protected_paths": ["secrets/*.env", "config/prod.json"],
                        "deny_commands": ["rm -rf /"],
                        "force_ask_commands": ["deploy prod"],
                        "ask_commands": ["npm publish"],
                    }
                ),
                encoding="utf-8",
            )
            agents_dir = root / ".agents"
            agents_dir.mkdir()

            # Built-in rule still enforced via workspacePaths.
            res_builtin = guard.evaluate_tool_call(
                {
                    "workspacePaths": [str(root)],
                    "toolCall": {
                        "name": "write_file",
                        "args": {"Path": ".vibe-core-protected.txt"},
                    },
                }
            )
            self.assertEqual(res_builtin["decision"], "deny")

            # Policy protected_paths enforced.
            res_secret = guard.evaluate_tool_call(
                {
                    "workspacePaths": [str(root)],
                    "toolCall": {"name": "edit_file", "args": {"Path": "secrets/app.env"}},
                }
            )
            self.assertEqual(res_secret["decision"], "deny")

            res_prod_cfg = guard.evaluate_tool_call(
                {
                    "workspacePaths": [str(root)],
                    "toolCall": {
                        "name": "write_file",
                        "args": {"Path": str(root / "config" / "prod.json")},
                    },
                }
            )
            self.assertEqual(res_prod_cfg["decision"], "deny")

            # Policy command rules enforced.
            res_deny_cmd = guard.evaluate_tool_call(
                {
                    "workspacePaths": [str(root)],
                    "toolCall": {"name": "run_command", "args": {"CommandLine": "rm -rf /"}},
                }
            )
            self.assertEqual(res_deny_cmd["decision"], "deny")

            res_force_ask = guard.evaluate_tool_call(
                {
                    "workspacePaths": [str(root)],
                    "toolCall": {"name": "run_command", "args": {"CommandLine": "deploy prod"}},
                }
            )
            self.assertEqual(res_force_ask["decision"], "force_ask")

            res_ask = guard.evaluate_tool_call(
                {
                    "workspacePaths": [str(root)],
                    "toolCall": {"name": "run_command", "args": {"CommandLine": "npm publish"}},
                }
            )
            self.assertEqual(res_ask["decision"], "ask")

            # Subprocess executed from .agents/ without workspacePaths resolves parent .vibe-core/policy.json.
            payload_no_ws = json.dumps(
                {"toolCall": {"name": "write_file", "args": {"Path": "secrets/db.env"}}}
            )
            proc = self._run_cli(payload_no_ws, cwd=agents_dir)
            out = self._parse_single_line_output(proc)
            self.assertEqual(out["decision"], "deny")

    def test_malformed_stdin_fails_open_with_stderr_warning(self) -> None:
        proc = self._run_cli("{not-valid-json")
        out = self._parse_single_line_output(proc)
        self.assertEqual(out["decision"], "allow")
        self.assertTrue(proc.stderr.decode("utf-8", errors="replace").strip())

    def test_malformed_policy_json_warns_and_keeps_builtin_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            policy_dir = root / ".vibe-core"
            policy_dir.mkdir(parents=True)
            (policy_dir / "policy.json").write_text("{broken json", encoding="utf-8")

            payload = json.dumps(
                {
                    "workspacePaths": [str(root)],
                    "toolCall": {
                        "name": "edit_file",
                        "args": {"Path": ".vibe-core-protected.txt"},
                    },
                }
            )
            proc = self._run_cli(payload)
            out = self._parse_single_line_output(proc)
            self.assertEqual(out["decision"], "deny")
            self.assertIn("Failed to load", proc.stderr.decode("utf-8", errors="replace"))

    def test_subprocess_strict_protojson_output_contract(self) -> None:
        payload = json.dumps(
            {
                "conversationId": "conv-1",
                "hookEventName": "PreToolUse",
                "toolCall": {"name": "run_command", "args": {"CommandLine": "git push origin main"}},
            }
        )
        proc = self._run_cli(payload)
        out = self._parse_single_line_output(proc)
        self.assertEqual(out["decision"], "force_ask")
        self.assertEqual(proc.stderr, b"")

    def test_utf8_bom_stdin_and_policy_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            policy_dir = root / ".vibe-core"
            policy_dir.mkdir(parents=True)
            policy_path = policy_dir / "policy.json"
            policy_path.write_text(
                json.dumps({"protected_paths": ["bom-secret.txt"]}),
                encoding="utf-8-sig",
            )
            self.assertTrue(policy_path.read_bytes().startswith(b"\xef\xbb\xbf"))

            payload_json = json.dumps(
                {
                    "workspacePaths": [str(root)],
                    "toolCall": {"name": "write_file", "args": {"Path": "bom-secret.txt"}},
                }
            )
            proc = subprocess.run(
                [sys.executable, "-S", str(GUARD_ENGINE)],
                input=b"\xef\xbb\xbf" + payload_json.encode("utf-8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
            self.assertEqual(proc.stderr, b"")
            self.assertFalse(proc.stdout.startswith(b"\xef\xbb\xbf"))
            out = self._parse_single_line_output(proc)
            self.assertEqual(out["decision"], "deny")


if __name__ == "__main__":
    unittest.main()
