"""Unit tests for core/hooks/guard_engine.py."""

from __future__ import annotations

import importlib.util
import json
import os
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
        extra_args: tuple[str, ...] = (),
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            [sys.executable, "-S", str(GUARD_ENGINE), *extra_args],
            input=raw_input.encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(cwd) if cwd is not None else None,
            env=env,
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
                ("write_file", ".vibe-core-41-protected.txt"),
                ("edit_file", ".vibe-core-41-protected.txt"),
                ("write_file", r"C:\repo\dir\..\.vibe-core-41-protected.txt"),
                ("edit_file", "/workspace/project/.vibe-core-41-protected.txt"),
                ("write_file", "sub/../.vibe-core-41-protected.txt"),
            ]
            for tool_name, target_path in cases:
                with self.subTest(tool=tool_name, path=target_path):
                    payload = {
                        "workspacePaths": [str(root)],
                        "toolCall": {"name": tool_name, "args": {"Path": target_path}},
                    }
                    result = guard.evaluate_tool_call(payload)
                    self.assertEqual(result["decision"], "deny")

    def test_builtin_git_push_deny(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            commands = [
                "git push",
                "git push origin main",
                "git push --force",
                "git push --force-with-lease",
                "git push origin +main:main",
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
                    self.assertEqual(result["decision"], "deny")

    def test_normal_files_and_safe_commands_allow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = [
                ("write_file", {"Path": "README.md"}),
                ("edit_file", {"Path": "src/app.py"}),
                ("run_command", {"CommandLine": "git status"}),
                ("run_command", {"CommandLine": "git diff"}),
                ("run_command", {"CommandLine": 'git log -n 3 --grep="push"'}),
                ("run_command", {"CommandLine": "git add ."}),
                ("run_command", {"CommandLine": "git fetch origin"}),
                ("run_command", {"CommandLine": "git rev-parse HEAD"}),
                ("run_command", {"CommandLine": "git branch -a"}),
                ("run_command", {"CommandLine": "git merge --abort"}),
                ("run_command", {"CommandLine": "git checkout main"}),
                ("run_command", {"CommandLine": "git checkout -b feat/new"}),
                ("run_command", {"CommandLine": 'echo "git push --force"'}),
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
            policy_dir = root / ".vibe-core-41"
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
                        "args": {"Path": ".vibe-core-41-protected.txt"},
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

            # Subprocess executed from .agents/ without workspacePaths resolves parent .vibe-core-41/policy.json.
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
            policy_dir = root / ".vibe-core-41"
            policy_dir.mkdir(parents=True)
            (policy_dir / "policy.json").write_text("{broken json", encoding="utf-8")

            payload = json.dumps(
                {
                    "workspacePaths": [str(root)],
                    "toolCall": {
                        "name": "edit_file",
                        "args": {"Path": ".vibe-core-41-protected.txt"},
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
        self.assertEqual(out["decision"], "deny")
        self.assertEqual(proc.stderr, b"")

        payload_ask = json.dumps(
            {
                "conversationId": "conv-1",
                "hookEventName": "PreToolUse",
                "toolCall": {"name": "run_command", "args": {"CommandLine": "git restore app.py"}},
            }
        )
        proc_ask = self._run_cli(payload_ask)
        out_ask = self._parse_single_line_output(proc_ask)
        self.assertEqual(out_ask["decision"], "force_ask")
        self.assertEqual(proc_ask.stderr, b"")

    def test_utf8_bom_stdin_and_policy_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            policy_dir = root / ".vibe-core-41"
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

    def test_portable_file_modify_operations_deny_and_allow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            policy_dir = root / ".vibe-core-41"
            policy_dir.mkdir(parents=True)
            (policy_dir / "policy.json").write_text(
                json.dumps({"protected_paths": ["secrets/*.env"]}),
                encoding="utf-8",
            )

            deny_cases = [
                ("write", [{"op": "write", "path": ".vibe-core-41-protected.txt"}]),
                ("edit", [{"op": "edit", "path": "secrets/app.env"}]),
                ("delete", [{"op": "delete", "path": ".vibe-core-41-protected.txt"}]),
                (
                    "move_from",
                    [{"op": "move", "from": ".vibe-core-41-protected.txt", "to": "tmp/renamed.txt"}],
                ),
                (
                    "move_to",
                    [{"op": "move", "from": "src/note.txt", "to": ".vibe-core-41-protected.txt"}],
                ),
                (
                    "multi_op_one_protected",
                    [
                        {"op": "write", "path": "README.md"},
                        {"op": "edit", "path": "secrets/db.env"},
                    ],
                ),
            ]
            for label, ops in deny_cases:
                with self.subTest(case=label):
                    payload = json.dumps(
                        {
                            "hook_event_name": "pre_tool_use",
                            "workspace_paths": [str(root)],
                            "tool_profile": {"name": "file.modify", "input": {"operations": ops}},
                        }
                    )
                    proc = self._run_cli(payload)
                    self.assertEqual(proc.stderr, b"")
                    out = self._parse_single_line_output(proc)
                    self.assertEqual(out["decision"], "deny")

            safe_ops = [
                {"op": "write", "path": "README.md"},
                {"op": "edit", "path": "src/app.py"},
                {"op": "delete", "path": "tmp/old.txt"},
                {"op": "move", "from": "docs/a.md", "to": "docs/b.md"},
            ]
            payload_allow = json.dumps(
                {
                    "hook_event_name": "pre_tool_use",
                    "workspace_paths": [str(root)],
                    "tool_profile": {"name": "file.modify", "input": {"operations": safe_ops}},
                }
            )
            proc_allow = self._run_cli(payload_allow)
            self.assertEqual(proc_allow.returncode, 0)
            self.assertEqual(proc_allow.stdout, b"")
            self.assertEqual(proc_allow.stderr, b"")

    def test_portable_shell_deny_force_ask_ask_and_allow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            policy_dir = root / ".vibe-core-41"
            policy_dir.mkdir(parents=True)
            (policy_dir / "policy.json").write_text(
                json.dumps(
                    {
                        "deny_commands": ["rm -rf /"],
                        "force_ask_commands": ["deploy prod"],
                        "ask_commands": ["npm publish"],
                    }
                ),
                encoding="utf-8",
            )

            prefix = "[Portable mode: confirmation required] "
            cases = [
                ("rm -rf /", False),
                ("git push origin main", False),
                ("git clean -fd", True),
                ("deploy prod", True),
                ("npm publish", True),
            ]
            for cmd, expect_prefix in cases:
                with self.subTest(cmd=cmd):
                    payload = json.dumps(
                        {
                            "hook_event_name": "pre_tool_use",
                            "workspace_paths": [str(root)],
                            "tool_profile": {"name": "shell", "input": {"command": cmd}},
                        }
                    )
                    proc = self._run_cli(payload)
                    self.assertEqual(proc.stderr, b"")
                    out = self._parse_single_line_output(proc)
                    self.assertEqual(out["decision"], "deny")
                    if expect_prefix:
                        self.assertTrue(out["reason"].startswith(prefix), msg=out["reason"])
                    else:
                        self.assertFalse(out["reason"].startswith(prefix), msg=out["reason"])

            payload_allow = json.dumps(
                {
                    "hook_event_name": "pre_tool_use",
                    "workspace_paths": [str(root)],
                    "tool_profile": {"name": "shell", "input": {"command": "git status"}},
                }
            )
            proc_allow = self._run_cli(payload_allow)
            self.assertEqual(proc_allow.returncode, 0)
            self.assertEqual(proc_allow.stdout, b"")
            self.assertEqual(proc_allow.stderr, b"")

    def test_portable_fallback_non_mutating_profile_and_fail_open(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # Fallback to tool_name / tool_input when tool_profile is absent.
            payload_deny = json.dumps(
                {
                    "hook_event_name": "pre_tool_use",
                    "workspace_paths": [str(root)],
                    "tool_name": "write_file",
                    "tool_input": {"path": ".vibe-core-41-protected.txt"},
                }
            )
            proc_deny = self._run_cli(payload_deny)
            self.assertEqual(proc_deny.stderr, b"")
            out_deny = self._parse_single_line_output(proc_deny)
            self.assertEqual(out_deny["decision"], "deny")

            payload_safe = json.dumps(
                {
                    "hook_event_name": "pre_tool_use",
                    "workspace_paths": [str(root)],
                    "tool_name": "run_command",
                    "tool_input": {"command": "git status"},
                }
            )
            proc_safe = self._run_cli(payload_safe)
            self.assertEqual(proc_safe.returncode, 0)
            self.assertEqual(proc_safe.stdout, b"")
            self.assertEqual(proc_safe.stderr, b"")

            # Non-mutating tool_profile (file.read) is ignored and returns empty stdout.
            payload_read = json.dumps(
                {
                    "hook_event_name": "pre_tool_use",
                    "workspace_paths": [str(root)],
                    "tool_profile": {
                        "name": "file.read",
                        "input": {"path": ".vibe-core-41-protected.txt"},
                    },
                }
            )
            proc_read = self._run_cli(payload_read)
            self.assertEqual(proc_read.returncode, 0)
            self.assertEqual(proc_read.stdout, b"")
            self.assertEqual(proc_read.stderr, b"")

        # Malformed portable JSON fails open with stderr warning and empty stdout.
        proc_bad = self._run_cli('{"hook_event_name": "pre_tool_use", broken')
        self.assertEqual(proc_bad.returncode, 0)
        self.assertEqual(proc_bad.stdout, b"")
        self.assertTrue(proc_bad.stderr.decode("utf-8", errors="replace").strip())

    def _init_git_repo(self, repo_dir: Path, branch: str = "main", remote_default: str | None = None) -> None:
        repo_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-b", branch], cwd=str(repo_dir), stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo_dir), check=True)
        subprocess.run(["git", "config", "user.name", "Tester"], cwd=str(repo_dir), check=True)
        (repo_dir / "note.txt").write_text("init\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(repo_dir), check=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo_dir), stdout=subprocess.PIPE, check=True)
        if remote_default:
            subprocess.run(
                ["git", "symbolic-ref", "refs/remotes/origin/HEAD", f"refs/remotes/origin/{remote_default}"],
                cwd=str(repo_dir),
                check=True,
            )

    def _eval_cmd(self, root: Path, command: str) -> str:
        payload = {
            "workspacePaths": [str(root)],
            "toolCall": {"name": "run_command", "args": {"CommandLine": command}},
        }
        return guard.evaluate_tool_call(payload)["decision"]

    def test_git_commit_amend_deny(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._init_git_repo(root, branch="feat/test")
            self.assertEqual(self._eval_cmd(root, "git commit --amend"), "deny")
            self.assertEqual(self._eval_cmd(root, "git commit --amen --no-edit"), "deny")
            self.assertEqual(self._eval_cmd(root, 'git commit -am "regular msg"'), "force_ask")
            self.assertEqual(self._eval_cmd(root, 'git commit -am "--amend"'), "force_ask")

    def test_git_commit_protected_main_and_master_deny(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            main_repo = Path(tmp) / "main_repo"
            master_repo = Path(tmp) / "master_repo"
            self._init_git_repo(main_repo, branch="main")
            self._init_git_repo(master_repo, branch="master")
            self.assertEqual(self._eval_cmd(main_repo, 'git commit -m "wip"'), "deny")
            self.assertEqual(self._eval_cmd(master_repo, 'git commit -m "wip"'), "deny")

    def test_git_commit_remote_origin_head_protected_deny(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._init_git_repo(root, branch="develop", remote_default="develop")
            self.assertEqual(self._eval_cmd(root, 'git commit -m "direct"'), "deny")

    def test_git_commit_feature_branch_force_ask(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._init_git_repo(root, branch="feat/test")
            self.assertEqual(self._eval_cmd(root, 'git commit -m "feat"'), "force_ask")

    def test_git_reset_hard_and_abbrev_deny(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for cmd in ("git reset --hard", "git reset --hard HEAD~1", "git reset --har", "git reset --ha"):
                with self.subTest(cmd=cmd):
                    self.assertEqual(self._eval_cmd(root, cmd), "deny")

    def test_git_reset_soft_and_mixed_force_ask(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for cmd in ("git reset", "git reset --soft HEAD~1", "git reset --mixed HEAD~1", "git reset HEAD file.py"):
                with self.subTest(cmd=cmd):
                    self.assertEqual(self._eval_cmd(root, cmd), "force_ask")

    def test_git_branch_delete_protected_deny(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._init_git_repo(root, branch="feat/test", remote_default="develop")
            cases = [
                "git branch -d main",
                "git branch -D master",
                "git branch --delete main",
                "git branch -Df main",
                "git branch -D develop",
                "git branch -rd origin/main",
            ]
            for cmd in cases:
                with self.subTest(cmd=cmd):
                    self.assertEqual(self._eval_cmd(root, cmd), "deny")

    def test_git_branch_delete_feature_force_ask_and_list_allow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._init_git_repo(root, branch="main")
            self.assertEqual(self._eval_cmd(root, "git branch -d feat/old"), "force_ask")
            self.assertEqual(self._eval_cmd(root, "git branch -D feat/old"), "force_ask")
            self.assertEqual(self._eval_cmd(root, "git branch --delete feat/old"), "force_ask")
            self.assertEqual(self._eval_cmd(root, "git branch"), "allow")
            self.assertEqual(self._eval_cmd(root, "git branch -a"), "allow")
            self.assertEqual(self._eval_cmd(root, "git branch --list main"), "allow")

    def test_git_restore_and_clean_force_ask(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for cmd in ("git restore app.py", "git restore --staged .", "git clean -fd", "git clean -n"):
                with self.subTest(cmd=cmd):
                    self.assertEqual(self._eval_cmd(root, cmd), "force_ask")

    def test_git_checkout_force_and_file_overwrite_force_ask(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = [
                "git checkout -f main",
                "git checkout --force feat/x",
                "git checkout -- app.py",
                "git checkout .",
                "git checkout HEAD app.py",
                "git checkout -p app.py",
                "git checkout -B main",
            ]
            for cmd in cases:
                with self.subTest(cmd=cmd):
                    self.assertEqual(self._eval_cmd(root, cmd), "force_ask")

    def test_git_checkout_branch_switch_and_create_allow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = [
                "git checkout main",
                "git checkout feat/new",
                "git checkout -b feat/new",
                "git checkout -b feat/new main",
            ]
            for cmd in cases:
                with self.subTest(cmd=cmd):
                    self.assertEqual(self._eval_cmd(root, cmd), "allow")

    def test_git_merge_force_ask_and_abort_allow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(self._eval_cmd(root, "git merge feat/x"), "force_ask")
            self.assertEqual(self._eval_cmd(root, "git merge --no-ff feat/x"), "force_ask")
            self.assertEqual(self._eval_cmd(root, "git merge --abort"), "allow")

    def test_compound_command_strongest_decision_priority(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(self._eval_cmd(root, "git status && git restore a.py && git push"), "deny")
            self.assertEqual(self._eval_cmd(root, "git status && git merge feat/a && git diff"), "force_ask")
            policy_dir = root / ".vibe-core-41"
            policy_dir.mkdir(parents=True)
            (policy_dir / "policy.json").write_text(
                json.dumps({"ask_commands": ["npm publish"]}), encoding="utf-8"
            )
            self.assertEqual(self._eval_cmd(root, "npm publish && git clean -fd"), "force_ask")
            self.assertEqual(self._eval_cmd(root, "npm publish && git push"), "deny")

    def test_trap1_attached_operators_split(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(self._eval_cmd(root, "echo a&&git push"), "deny")
            self.assertEqual(self._eval_cmd(root, "echo a;git reset --hard"), "deny")
            self.assertEqual(self._eval_cmd(root, "true||git restore a.py"), "force_ask")
            self.assertEqual(self._eval_cmd(root, "(git push)"), "deny")

    def test_trap2_windows_backslash_and_git_exe_normalization(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = [
                (r"cd C:\repo && git.exe push", "deny"),
                (r'"C:\Program Files\Git\bin\GIT.EXE" push', "deny"),
                (r"C:\Git\bin\GIT.EXE push", "deny"),
                (r".\git.cmd reset --hard", "deny"),
                (r"cd C:\repo\ && git.exe status", "allow"),
            ]
            for cmd, expected in cases:
                with self.subTest(cmd=cmd):
                    self.assertEqual(self._eval_cmd(root, cmd), expected)

    def test_trap3_command_substitutions_and_backticks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(self._eval_cmd(root, "echo $(git push)"), "deny")
            self.assertEqual(self._eval_cmd(root, 'echo "$(git reset --hard)"'), "deny")
            self.assertEqual(self._eval_cmd(root, "echo `git push`"), "deny")
            self.assertEqual(self._eval_cmd(root, 'echo "`git commit --amend`"'), "deny")
            self.assertEqual(self._eval_cmd(root, "echo '$(git push)'"), "allow")

    def test_trap3_nested_shells_cmd_posix_and_powershell(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = [
                ('cmd /c "git reset --hard"', "deny"),
                ('sh -c "git push"', "deny"),
                ('bash -c "git branch -D main"', "deny"),
                ("bash -lc 'git push --force'", "deny"),
                ('zsh -c "git clean -fd"', "force_ask"),
                ('powershell -Command "git branch -D main"', "deny"),
                ('powershell -c "git push"', "deny"),
                ('pwsh -c "git merge feat/x"', "force_ask"),
            ]
            for cmd, expected in cases:
                with self.subTest(cmd=cmd):
                    self.assertEqual(self._eval_cmd(root, cmd), expected)

    def test_trap3_wrappers_env_sudo_timeout_xargs_command(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = [
                ("env FOO=1 git push", "deny"),
                ("sudo -u root git clean -fd", "force_ask"),
                ("timeout 30 git reset --hard", "deny"),
                ("xargs -I {} git push origin {}", "deny"),
                ("command git push", "deny"),
                ("command -v git", "allow"),
            ]
            for cmd, expected in cases:
                with self.subTest(cmd=cmd):
                    self.assertEqual(self._eval_cmd(root, cmd), expected)

    def test_trap3_depth_limit_exceeded_force_ask(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nested = "sh -c \"sh -c 'sh -c \\\"sh -c \\\\\\\"sh -c git_push\\\\\\\"\\\"'\""
            # Build clean 6-level nesting using $() substitutions.
            cmd = "$($($($($($(git status))))))"
            self.assertEqual(self._eval_cmd(root, cmd), "force_ask")
            self.assertEqual(self._eval_cmd(root, "$($($($($($(echo hi))))))"), "allow")
            self.assertIsInstance(nested, str)

    def test_trap4_strings_comments_and_midword_hash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._init_git_repo(root, branch="feat/test")
            self.assertEqual(self._eval_cmd(root, 'echo "git push --force"'), "allow")
            self.assertEqual(self._eval_cmd(root, 'git commit -m "fix git reset --hard"'), "force_ask")
            self.assertEqual(self._eval_cmd(root, "# git push"), "allow")
            self.assertEqual(self._eval_cmd(root, "git status; # git push"), "allow")
            self.assertEqual(self._eval_cmd(root, "echo foo#bar && git push"), "deny")

    def test_trap4_git_global_options_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._init_git_repo(root, branch="main")
            cases = [
                f'git -C "{root}" push',
                "git -c core.autocrlf=false push",
                f'git --git-dir "{root / ".git"}" push',
                f'git --git-dir="{root / ".git"}" reset --hard',
                f'git --work-tree "{root}" --namespace ns --super-prefix sp --config-env K=V push',
                f'git --work-tree="{root}" --namespace=ns --super-prefix=sp --config-env=K=V commit -m "x"',
            ]
            for cmd in cases:
                with self.subTest(cmd=cmd):
                    self.assertEqual(self._eval_cmd(root, cmd), "deny")

    def test_trap5_cd_pushd_set_location_and_git_c_repo_tracking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            main_repo = base / "repo_main"
            feat_repo = base / "repo_feat"
            self._init_git_repo(main_repo, branch="main")
            self._init_git_repo(feat_repo, branch="feat/test")

            self.assertEqual(self._eval_cmd(base, f'cd "{main_repo}" && git commit -m "x"'), "deny")
            self.assertEqual(self._eval_cmd(base, f'cd "{feat_repo}" && git commit -m "x"'), "force_ask")
            self.assertEqual(self._eval_cmd(base, f'pushd "{main_repo}" && git commit -m "x"'), "deny")
            self.assertEqual(self._eval_cmd(base, f'Set-Location "{main_repo}"; git commit -m "x"'), "deny")
            self.assertEqual(self._eval_cmd(base, f'git -C "{main_repo}" commit -m "x"'), "deny")
            self.assertEqual(self._eval_cmd(base, f'git -C "{feat_repo}" commit -m "x"'), "force_ask")

    def test_trap5_unclosed_quote_and_dynamic_var_fail_safe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = [
                'git commit -m "unclosed',
                "cd $TARGET && git commit -m x",
                "cd %TARGET% && git commit -m x",
            ]
            for cmd in cases:
                with self.subTest(cmd=cmd):
                    self.assertEqual(self._eval_cmd(root, cmd), "force_ask")
                    portable_payload = json.dumps(
                        {
                            "hook_event_name": "pre_tool_use",
                            "workspace_paths": [str(root)],
                            "tool_profile": {"name": "shell", "input": {"command": cmd}},
                        }
                    )
                    proc = self._run_cli(portable_payload)
                    out = self._parse_single_line_output(proc)
                    self.assertEqual(out["decision"], "deny")
                    self.assertTrue(
                        out["reason"].startswith("[Portable mode: confirmation required] "),
                        msg=out["reason"],
                    )

    def _parse_grok_output(self, proc: subprocess.CompletedProcess[bytes]) -> dict[str, str]:
        self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode("utf-8", errors="replace"))
        stdout_text = proc.stdout.decode("utf-8")
        lines = stdout_text.splitlines()
        self.assertEqual(len(lines), 1, msg=f"Expected 1-line stdout, got: {stdout_text!r}")
        data = json.loads(lines[0])
        self.assertIn("permission", data)
        return data

    def test_grok_build_before_shell_execution_decisions(self) -> None:
        args = ("--harness", "grok-build", "--event", "before_shell_execution")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            main_repo = base / "repo_main"
            feat_repo = base / "repo_feat"
            self._init_git_repo(main_repo, branch="main")
            self._init_git_repo(feat_repo, branch="feat/grok")

            proc_push = self._run_cli(
                json.dumps({"command": "git push", "workspace_roots": [str(main_repo)]}),
                extra_args=args,
            )
            out_push = self._parse_grok_output(proc_push)
            self.assertEqual(out_push["permission"], "deny")
            self.assertEqual(out_push["user_message"], out_push["agent_message"])

            proc_main_commit = self._run_cli(
                json.dumps({"command": 'git commit -m "wip"', "workspace_roots": [str(main_repo)]}),
                extra_args=args,
            )
            out_main_commit = self._parse_grok_output(proc_main_commit)
            self.assertEqual(out_main_commit["permission"], "deny")
            self.assertEqual(out_main_commit["user_message"], out_main_commit["agent_message"])

            proc_feat_commit = self._run_cli(
                json.dumps({"command": 'git commit -m "feat"', "workspace_roots": [str(feat_repo)]}),
                extra_args=args,
            )
            out_feat_commit = self._parse_grok_output(proc_feat_commit)
            self.assertEqual(out_feat_commit["permission"], "ask")
            self.assertEqual(out_feat_commit["user_message"], out_feat_commit["agent_message"])

            proc_echo = self._run_cli(
                json.dumps({"command": 'echo "git push"', "workspace_roots": [str(main_repo)]}),
                extra_args=args,
            )
            out_echo = self._parse_grok_output(proc_echo)
            self.assertEqual(out_echo, {"permission": "allow"})

            proc_bad = self._run_cli("{broken-json", extra_args=args)
            out_bad = self._parse_grok_output(proc_bad)
            self.assertEqual(out_bad, {"permission": "allow"})
            self.assertTrue(proc_bad.stderr.decode("utf-8", errors="replace").strip())

            env = dict(os.environ)
            env["CURSOR_PROJECT_DIR"] = str(main_repo)
            proc_env = self._run_cli(
                json.dumps({"command": 'git commit -m "env"'}),
                cwd=base,
                extra_args=args,
                env=env,
            )
            out_env = self._parse_grok_output(proc_env)
            self.assertEqual(out_env["permission"], "deny")

    def test_grok_build_pre_tool_use_file_tools_and_ask_fallback(self) -> None:
        args = ("--harness", "grok-build", "--event", "pre_tool_use")
        prefix = "[Grok Build preToolUse: confirmation required] "
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for tool_name in ("Write", "Edit", "StrReplace", "Delete"):
                with self.subTest(tool=tool_name, target="protected"):
                    payload = json.dumps(
                        {
                            "hook_event_name": "preToolUse",
                            "workspace_roots": [str(root)],
                            "tool_name": tool_name,
                            "tool_input": {"file_path": ".vibe-core-41-protected.txt"},
                        }
                    )
                    out = self._parse_grok_output(self._run_cli(payload, extra_args=args))
                    self.assertEqual(out["permission"], "deny")
                    self.assertEqual(out["user_message"], out["agent_message"])

            for tool_name, rel_path in (("Write", "README.md"), ("Edit", "src/app.py")):
                with self.subTest(tool=tool_name, target=rel_path):
                    payload = json.dumps(
                        {
                            "hook_event_name": "preToolUse",
                            "workspace_roots": [str(root)],
                            "tool_name": tool_name,
                            "tool_input": {"file_path": rel_path},
                        }
                    )
                    out = self._parse_grok_output(self._run_cli(payload, extra_args=args))
                    self.assertEqual(out, {"permission": "allow"})

            for shell_tool in ("Shell", "Bash"):
                with self.subTest(shell_tool=shell_tool):
                    payload = json.dumps(
                        {
                            "hook_event_name": "preToolUse",
                            "workspace_roots": [str(root)],
                            "tool_name": shell_tool,
                            "tool_input": {"command": "git clean -fd"},
                        }
                    )
                    out = self._parse_grok_output(self._run_cli(payload, extra_args=args))
                    self.assertEqual(out["permission"], "deny")
                    self.assertTrue(out["user_message"].startswith(prefix), msg=out["user_message"])
                    self.assertEqual(out["user_message"], out["agent_message"])

    def test_grok_build_wrapper_executes_cross_platform_shell(self) -> None:
        cmd = (
            "./core/hooks/run-hook.cmd ./core/hooks/guard_engine.py "
            "--harness grok-build --event before_shell_execution"
        )
        for shell_cmd, expected_permission in (
            ("git push", "deny"),
            ('echo "git push"', "allow"),
        ):
            with self.subTest(command=shell_cmd):
                payload = json.dumps({"command": shell_cmd}).encode("utf-8")
                if sys.platform == "win32":
                    argv = ["powershell.exe", "-NoProfile", "-Command", cmd]
                else:
                    argv = ["sh", "-c", cmd]
                proc = subprocess.run(
                    argv,
                    input=payload,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    cwd=str(REPO_ROOT),
                    check=False,
                )
                out = self._parse_grok_output(proc)
                self.assertEqual(out["permission"], expected_permission)

    def test_antigravity_native_and_portable_still_deny_feature_branch_push(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._init_git_repo(root, branch="main")
            subprocess.run(["git", "checkout", "-b", "cursor/feature"], cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
            cmd = "git push -u origin cursor/feature"

            native_payload = {
                "workspacePaths": [str(root)],
                "toolCall": {"name": "run_command", "args": {"CommandLine": cmd}},
            }
            self.assertEqual(guard.evaluate_tool_call(native_payload)["decision"], "deny")
            self.assertEqual(guard.evaluate_tool_call(native_payload, protocol="portable")["decision"], "deny")

            proc_native = self._run_cli(json.dumps(native_payload))
            self.assertEqual(self._parse_single_line_output(proc_native)["decision"], "deny")

            portable_payload = {
                "hook_event_name": "pre_tool_use",
                "workspace_paths": [str(root)],
                "tool_profile": {"name": "shell", "input": {"command": cmd}},
            }
            proc_portable = self._run_cli(json.dumps(portable_payload))
            out_portable = self._parse_single_line_output(proc_portable)
            self.assertEqual(out_portable["decision"], "deny")
            self.assertFalse(out_portable["reason"].startswith("[Portable mode: confirmation required] "))

    def test_grok_build_cloud_branch_push_allow_and_deny_matrix(self) -> None:
        args = ("--harness", "grok-build", "--event", "before_shell_execution")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            self._init_git_repo(repo, branch="main")
            subprocess.run(["git", "checkout", "-b", "cursor/feature"], cwd=str(repo), stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)

            allow_commands = (
                "git push origin cursor/feature",
                "git push -u origin cursor/feature",
                "git push origin HEAD",
                "git push origin HEAD:cursor/feature",
                "git push origin refs/heads/cursor/feature",
                "git push --repo=origin cursor/feature",
                "git push origin feature-main",
                "git push -o ci.skip origin cursor/feature",
                "git push --signed=if-asked origin cursor/feature",
            )
            for cmd in allow_commands:
                with self.subTest(expected="allow", cmd=cmd):
                    payload = {"command": cmd, "workspace_roots": [str(repo)]}
                    res = guard.evaluate_tool_call(payload, event="before_shell_execution", protocol="grok-build")
                    self.assertEqual(res["decision"], "allow", msg=res["reason"])

            deny_commands = (
                "git push",
                "git push origin",
                "git push origin main",
                "git push origin MAIN",
                "git push origin HEAD:main",
                "git push origin HEAD:refs/heads/main",
                "git push --repo=origin HEAD:main",
                "git push --repo origin HEAD:main",
                "git push --force origin cursor/feature",
                "git push -uf origin cursor/feature",
                "git push origin +cursor/feature",
                "git push --force-with-lease origin cursor/feature",
                "git push --force-with-lease=refs/heads/cursor/feature origin cursor/feature",
                "git push --force-if-includes origin cursor/feature",
                "git push --for origin cursor/feature",
                "git push --delete origin cursor/feature",
                "git push -d origin cursor/feature",
                "git push -ud origin cursor/feature",
                "git push origin :cursor/feature",
                "git push origin cursor/feature:",
                "git push --all",
                "git push --mirror",
                "git push --tags",
                "git push --branches",
                "git push --prune",
                "git push --no-verify origin cursor/feature",
                "git push --no-ver origin cursor/feature",
                "git push origin refs/tags/v1.0.0",
                'git push origin "cursor/*"',
                "git push origin $BRANCH",
                "git push --repo=$REMOTE cursor/feature",
                "git push --signed origin main cursor/feature",
                "git push origin -- +cursor/feature",
            )
            for cmd in deny_commands:
                with self.subTest(expected="deny", cmd=cmd):
                    payload = {"command": cmd, "workspace_roots": [str(repo)]}
                    res = guard.evaluate_tool_call(payload, event="before_shell_execution", protocol="grok-build")
                    self.assertEqual(res["decision"], "deny", msg=f"{cmd} -> {res}")
                    if cmd in ("git push", "git push origin"):
                        self.assertIn("git push -u origin <branch>", res["reason"])

            proc_allow = self._run_cli(
                json.dumps({"command": "git push -u origin cursor/feature", "workspace_roots": [str(repo)]}),
                extra_args=args,
            )
            self.assertEqual(self._parse_grok_output(proc_allow), {"permission": "allow"})

            proc_deny = self._run_cli(
                json.dumps({"command": "git push origin main", "workspace_roots": [str(repo)]}),
                extra_args=args,
            )
            out_deny = self._parse_grok_output(proc_deny)
            self.assertEqual(out_deny["permission"], "deny")

            # HEAD on main branch is denied.
            subprocess.run(["git", "checkout", "main"], cwd=str(repo), stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
            res_main_head = guard.evaluate_tool_call(
                {"command": "git push origin HEAD", "workspace_roots": [str(repo)]},
                event="before_shell_execution",
                protocol="grok-build",
            )
            self.assertEqual(res_main_head["decision"], "deny")

            # Detached HEAD is denied (fail-closed).
            subprocess.run(["git", "checkout", "--detach", "HEAD"], cwd=str(repo), stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
            res_detached = guard.evaluate_tool_call(
                {"command": "git push origin HEAD", "workspace_roots": [str(repo)]},
                event="before_shell_execution",
                protocol="grok-build",
            )
            self.assertEqual(res_detached["decision"], "deny")

            # Custom origin/HEAD protected branch (develop) is denied case-insensitively.
            custom_repo = base / "custom_repo"
            self._init_git_repo(custom_repo, branch="cursor/feature", remote_default="develop")
            for target in ("develop", "DEVELOP"):
                with self.subTest(expected="deny", custom_protected=target):
                    res_custom = guard.evaluate_tool_call(
                        {"command": f"git push origin {target}", "workspace_roots": [str(custom_repo)]},
                        event="before_shell_execution",
                        protocol="grok-build",
                    )
                    self.assertEqual(res_custom["decision"], "deny")


if __name__ == "__main__":
    unittest.main()
