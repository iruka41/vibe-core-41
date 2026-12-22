"""Unit tests for adapters/sync.py."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
SYNC_SCRIPT = REPO_ROOT / "adapters" / "sync.py"


def _write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _write_text(path: Path, text: str, *, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding=encoding, newline="\n") as handle:
        handle.write(text)


def _make_manifest(project_root: Path, extra: dict | None = None) -> None:
    data: dict = {
        "schema_version": 1,
        "project_name": "sample-project",
        "harness_dir": ".harness",
        "hook_mode": "relative",
        "rules": {"core": ["*"], "project": [".vibe-core-41/rules/*.md"]},
        "skills": {"core": ["*"]},
        "hooks": {"enabled": True},
    }
    if extra:
        data.update(extra)
    _write_json(project_root / ".vibe-core-41" / "manifest.json", data)


def _run_sync(*args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, str(SYNC_SCRIPT), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


class SyncAdapterTests(unittest.TestCase):
    def test_dry_run_makes_no_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _make_manifest(project)

            proc = _run_sync("--project", str(project), "--dry-run")
            self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode("utf-8", errors="replace"))
            stdout = proc.stdout.decode("utf-8")
            self.assertIn("CREATE", stdout)
            self.assertIn("AGENTS.md", stdout)
            self.assertFalse((project / "AGENTS.md").exists())
            self.assertFalse((project / ".agents").exists())
            self.assertFalse((project / ".vibe-core-41" / ".managed-files.json").exists())

    def test_apply_check_and_drift_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _make_manifest(project)
            _write_text(project / ".vibe-core-41" / "rules" / "10-local.md", "# 로컬 규칙\n테스트 규칙이다.\n")

            proc_apply = _run_sync("--project", str(project), "--apply")
            self.assertEqual(
                proc_apply.returncode, 0, msg=proc_apply.stderr.decode("utf-8", errors="replace")
            )

            agents_text = (project / "AGENTS.md").read_text(encoding="utf-8")
            self.assertIn("<!-- vibe-core-41:core-rules:start -->", agents_text)
            self.assertIn("<!-- vibe-core-41:core-rules:end -->", agents_text)
            self.assertIn("<!-- vibe-core-41:project-rules:start -->", agents_text)
            self.assertIn("<!-- vibe-core-41:project-rules:end -->", agents_text)
            self.assertIn("[VIBE-CORE-41-RULE-OK]", agents_text)
            self.assertIn("전역 핵심 운영 원칙", agents_text)
            self.assertIn("안티-AI-슬롭 디자인 가드레일", agents_text)
            self.assertLess(
                agents_text.index("[VIBE-CORE-41-RULE-OK]"),
                agents_text.index("전역 핵심 운영 원칙"),
            )
            self.assertLess(
                agents_text.index("전역 핵심 운영 원칙"),
                agents_text.index("안티-AI-슬롭 디자인 가드레일"),
            )
            self.assertIn("테스트 규칙이다.", agents_text)

            skill_path = project / ".agents" / "skills" / "vibe-core-41-ping" / "SKILL.md"
            self.assertTrue(skill_path.is_file())
            self.assertIn("[VIBE-CORE-41-SKILL-OK]", skill_path.read_text(encoding="utf-8"))
            code_map_skill = project / ".agents" / "skills" / "vibe-core-41-code-map" / "SKILL.md"
            self.assertTrue(code_map_skill.is_file())
            self.assertIn("name: vibe-core-41-code-map", code_map_skill.read_text(encoding="utf-8"))
            design_lint_skill = project / ".agents" / "skills" / "vibe-core-41-design-lint" / "SKILL.md"
            self.assertTrue(design_lint_skill.is_file())
            self.assertIn("name: vibe-core-41-design-lint", design_lint_skill.read_text(encoding="utf-8"))
            update_skill = project / ".agents" / "skills" / "vibe-core-41-update" / "SKILL.md"
            self.assertTrue(update_skill.is_file())
            self.assertIn("name: vibe-core-41-update", update_skill.read_text(encoding="utf-8"))

            managed = json.loads(
                (project / ".vibe-core-41" / ".managed-files.json").read_text(encoding="utf-8")
            )
            self.assertIn("AGENTS.md", managed["files"])
            self.assertIn(".agents/hooks.json", managed["files"])
            self.assertIn(".agents/skills/vibe-core-41-ping/SKILL.md", managed["files"])
            self.assertIn(".agents/skills/vibe-core-41-code-map/SKILL.md", managed["files"])
            self.assertIn(".agents/skills/vibe-core-41-design-lint/SKILL.md", managed["files"])
            self.assertIn(".agents/skills/vibe-core-41-update/SKILL.md", managed["files"])

            proc_check_ok = _run_sync("--project", str(project), "--check")
            self.assertEqual(proc_check_ok.returncode, 0, msg=proc_check_ok.stdout.decode("utf-8"))

            # Drift causes --check to exit 1 without mutating the file.
            _write_text(skill_path, "tampered\n")
            proc_check_drift = _run_sync("--project", str(project), "--check")
            self.assertEqual(proc_check_drift.returncode, 1)
            self.assertEqual(skill_path.read_text(encoding="utf-8"), "tampered\n")

    def test_existing_project_skill_preserved_on_apply_and_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _make_manifest(project)
            local_skill = project / ".agents" / "skills" / "local-skill" / "SKILL.md"
            _write_text(local_skill, "---\nname: local-skill\ndescription: keep\n---\n")

            proc1 = _run_sync("--project", str(project), "--apply")
            self.assertEqual(proc1.returncode, 0, msg=proc1.stderr.decode("utf-8", errors="replace"))
            self.assertTrue(local_skill.is_file())
            self.assertTrue((project / ".agents" / "skills" / "vibe-core-41-ping" / "SKILL.md").is_file())

            # Remove core skills from selection; managed canary skill is cleaned up, local skill survives.
            _make_manifest(project, {"skills": {"core": []}})
            proc2 = _run_sync("--project", str(project), "--apply")
            self.assertEqual(proc2.returncode, 0, msg=proc2.stderr.decode("utf-8", errors="replace"))
            self.assertFalse((project / ".agents" / "skills" / "vibe-core-41-ping").exists())
            self.assertTrue(local_skill.is_file())
            self.assertIn("name: local-skill", local_skill.read_text(encoding="utf-8"))

    def test_ownership_conflict_refuses_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _make_manifest(project)
            unmanaged = project / ".agents" / "skills" / "vibe-core-41-ping" / "SKILL.md"
            _write_text(unmanaged, "custom user content\n")

            proc = _run_sync("--project", str(project), "--apply")
            self.assertEqual(proc.returncode, 2)
            self.assertIn("Ownership conflict", proc.stderr.decode("utf-8"))
            self.assertEqual(unmanaged.read_text(encoding="utf-8"), "custom user content\n")

    def test_preserves_custom_hooks_and_inline_project_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _make_manifest(project)
            _write_json(
                project / ".agents" / "hooks.json",
                {"custom-hook": {"enabled": True, "PreToolUse": []}},
            )
            _write_text(project / "AGENTS.md", "# 기존 프로젝트 지침\n유지되어야 한다.\n")

            proc = _run_sync("--project", str(project), "--apply")
            self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode("utf-8", errors="replace"))

            hooks = json.loads((project / ".agents" / "hooks.json").read_text(encoding="utf-8"))
            self.assertIn("custom-hook", hooks)
            self.assertIn("vibe-core-41-guard", hooks)

            agents_text = (project / "AGENTS.md").read_text(encoding="utf-8")
            self.assertIn("유지되어야 한다.", agents_text)
            self.assertIn("[VIBE-CORE-41-RULE-OK]", agents_text)

    def test_hooks_json_identical_across_all_oses(self) -> None:
        for mode, expected_cmd, expected_post_cmd in (
            (
                "relative",
                '"../.harness/core/hooks/run-hook.cmd" ../.harness/core/hooks/guard_engine.py',
                '"../.harness/core/hooks/run-hook.cmd" ../.harness/core/hooks/post_check.py',
            ),
            (
                "copy",
                '"./hooks/run-hook.cmd" ./hooks/guard_engine.py',
                '"./hooks/run-hook.cmd" ./hooks/post_check.py',
            ),
        ):
            with self.subTest(hook_mode=mode), tempfile.TemporaryDirectory() as tmp:
                project = Path(tmp)
                _make_manifest(project, {"hook_mode": mode})
                hooks_path = project / ".agents" / "hooks.json"

                raw_by_os: dict[str, bytes] = {}
                for target_os in ("windows", "darwin", "linux"):
                    proc = _run_sync("--project", str(project), "--apply", "--os", target_os)
                    self.assertEqual(
                        proc.returncode, 0, msg=proc.stderr.decode("utf-8", errors="replace")
                    )
                    raw_by_os[target_os] = hooks_path.read_bytes()
                    hooks = json.loads(raw_by_os[target_os].decode("utf-8"))
                    cmd = hooks["vibe-core-41-guard"]["PreToolUse"][0]["hooks"][0]["command"]
                    self.assertEqual(cmd, expected_cmd)
                    post_block = hooks["vibe-core-41-guard"]["PostToolUse"][0]
                    self.assertEqual(
                        post_block["matcher"],
                        "write_file|edit_file|write_to_file|replace_file_content|multi_replace_file_content",
                    )
                    self.assertEqual(post_block["hooks"][0]["command"], expected_post_cmd)
                    self.assertEqual(post_block["hooks"][0]["timeout"], 5)

                self.assertEqual(raw_by_os["windows"], raw_by_os["darwin"])
                self.assertEqual(raw_by_os["darwin"], raw_by_os["linux"])

    def test_hook_copy_mode_executes_and_cleans_up_on_switch_back(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _make_manifest(project, {"hook_mode": "copy"})

            proc_copy = _run_sync("--project", str(project), "--apply")
            self.assertEqual(proc_copy.returncode, 0, msg=proc_copy.stderr.decode("utf-8"))

            copied_hook = project / ".agents" / "hooks" / "guard_engine.py"
            copied_post_check = project / ".agents" / "hooks" / "post_check.py"
            copied_wrapper = project / ".agents" / "hooks" / "run-hook.cmd"
            copied_tool = project / ".agents" / "tools" / "code_map.py"
            copied_lint = project / ".agents" / "tools" / "design_lint.py"
            copied_update = project / ".agents" / "tools" / "vibe_core_41_update.py"
            self.assertTrue(copied_hook.is_file())
            self.assertTrue(copied_post_check.is_file())
            self.assertTrue(copied_wrapper.is_file())
            self.assertTrue(copied_tool.is_file())
            self.assertTrue(copied_lint.is_file())
            self.assertTrue(copied_update.is_file())

            post_bytes = copied_post_check.read_bytes()
            self.assertFalse(post_bytes.startswith(b"\xef\xbb\xbf"))
            self.assertNotIn(b"\r", post_bytes)

            wrapper_bytes = copied_wrapper.read_bytes()
            self.assertFalse(wrapper_bytes.startswith(b"\xef\xbb\xbf"))
            self.assertNotIn(b"\r", wrapper_bytes)
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(copied_wrapper.stat().st_mode), 0o755)

            managed = json.loads(
                (project / ".vibe-core-41" / ".managed-files.json").read_text(encoding="utf-8")
            )
            self.assertIn(".agents/hooks/post_check.py", managed["files"])
            self.assertIn(".agents/hooks/run-hook.cmd", managed["files"])
            self.assertIn(".agents/tools/code_map.py", managed["files"])
            self.assertIn(".agents/tools/design_lint.py", managed["files"])
            self.assertIn(".agents/tools/vibe_core_41_update.py", managed["files"])

            tool_proc = subprocess.run(
                [sys.executable, "-S", str(copied_tool), "--project", str(project)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
            self.assertEqual(tool_proc.returncode, 0, msg=tool_proc.stderr.decode("utf-8"))
            self.assertTrue((project / ".vibe-core-41" / "map" / "CODE_MAP.md").is_file())
            self.assertTrue((project / ".vibe-core-41" / "map" / "code-map.html").is_file())

            hooks = json.loads((project / ".agents" / "hooks.json").read_text(encoding="utf-8"))
            cmd = hooks["vibe-core-41-guard"]["PreToolUse"][0]["hooks"][0]["command"]
            self.assertEqual(cmd, '"./hooks/run-hook.cmd" ./hooks/guard_engine.py')
            post_cmd = hooks["vibe-core-41-guard"]["PostToolUse"][0]["hooks"][0]["command"]
            self.assertEqual(post_cmd, '"./hooks/run-hook.cmd" ./hooks/post_check.py')

            # Execute copied hook from .agents/ just like Antigravity does.
            hook_proc = subprocess.run(
                [sys.executable, "-S", "./hooks/guard_engine.py"],
                input=json.dumps(
                    {
                        "toolCall": {
                            "name": "write_file",
                            "args": {"Path": ".vibe-core-41-protected.txt"},
                        }
                    }
                ).encode("utf-8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(project / ".agents"),
                check=False,
            )
            self.assertEqual(hook_proc.returncode, 0, msg=hook_proc.stderr.decode("utf-8"))
            result = json.loads(hook_proc.stdout.decode("utf-8").strip())
            self.assertEqual(result["decision"], "deny")

            # Switching back to relative mode removes the previously copied managed hook & tool.
            _make_manifest(project, {"hook_mode": "relative"})
            proc_rel = _run_sync("--project", str(project), "--apply")
            self.assertEqual(proc_rel.returncode, 0, msg=proc_rel.stderr.decode("utf-8"))
            self.assertFalse(copied_hook.exists())
            self.assertFalse(copied_post_check.exists())
            self.assertFalse(copied_wrapper.exists())
            self.assertFalse((project / ".agents" / "hooks").exists())
            self.assertFalse(copied_tool.exists())
            self.assertFalse(copied_lint.exists())
            self.assertFalse(copied_update.exists())
            self.assertFalse((project / ".agents" / "tools").exists())

    def test_run_hook_wrapper_executes_via_os_shell_with_stdin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _make_manifest(project, {"hook_mode": "copy"})

            proc_copy = _run_sync("--project", str(project), "--apply")
            self.assertEqual(
                proc_copy.returncode, 0, msg=proc_copy.stderr.decode("utf-8", errors="replace")
            )

            hooks = json.loads((project / ".agents" / "hooks.json").read_text(encoding="utf-8"))
            cmd = hooks["vibe-core-41-guard"]["PreToolUse"][0]["hooks"][0]["command"]
            self.assertEqual(cmd, '"./hooks/run-hook.cmd" ./hooks/guard_engine.py')

            payload = json.dumps(
                {
                    "toolCall": {
                        "name": "write_file",
                        "args": {"Path": ".vibe-core-41-protected.txt"},
                    }
                }
            ).encode("utf-8")

            if sys.platform == "win32":
                hook_proc = subprocess.run(
                    cmd,
                    shell=True,
                    input=payload,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    cwd=str(project / ".agents"),
                    check=False,
                )
            else:
                hook_proc = subprocess.run(
                    ["sh", "-c", cmd],
                    input=payload,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    cwd=str(project / ".agents"),
                    check=False,
                )

            self.assertEqual(
                hook_proc.returncode,
                0,
                msg=hook_proc.stderr.decode("utf-8", errors="replace"),
            )
            result = json.loads(hook_proc.stdout.decode("utf-8").strip())
            self.assertEqual(result["decision"], "deny")

    def test_sync_preserves_manifest_update_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            metadata = {
                "source_repo": "https://github.com/iruka41/vibe-core-41.git",
                "source_ref": "main",
                "source_commit": "0123456789abcdef0123456789abcdef01234567",
                "vibe_core_41_version": "0.1.0-alpha",
                "updated_at_utc": "2026-12-21T00:00:00Z",
            }
            _make_manifest(project, metadata)
            manifest_path = project / ".vibe-core-41" / "manifest.json"
            before = manifest_path.read_text(encoding="utf-8")

            proc_apply = _run_sync("--project", str(project), "--apply")
            self.assertEqual(proc_apply.returncode, 0, msg=proc_apply.stderr.decode("utf-8"))
            proc_check = _run_sync("--project", str(project), "--check")
            self.assertEqual(proc_check.returncode, 0, msg=proc_check.stdout.decode("utf-8"))
            self.assertEqual(manifest_path.read_text(encoding="utf-8"), before)

    def test_tools_ownership_protection_in_copy_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _make_manifest(project, {"hook_mode": "copy"})
            unmanaged_tool = project / ".agents" / "tools" / "code_map.py"
            _write_text(unmanaged_tool, "# custom unmanaged code map\n")

            proc_conflict = _run_sync("--project", str(project), "--apply")
            self.assertEqual(proc_conflict.returncode, 2)
            self.assertIn("Ownership conflict", proc_conflict.stderr.decode("utf-8"))
            self.assertEqual(
                unmanaged_tool.read_text(encoding="utf-8"), "# custom unmanaged code map\n"
            )

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _make_manifest(project, {"hook_mode": "copy"})
            custom_tool = project / ".agents" / "tools" / "custom.py"
            _write_text(custom_tool, "# user custom tool\n")

            proc_copy = _run_sync("--project", str(project), "--apply")
            self.assertEqual(proc_copy.returncode, 0, msg=proc_copy.stderr.decode("utf-8"))
            self.assertTrue((project / ".agents" / "tools" / "code_map.py").is_file())
            self.assertTrue(custom_tool.is_file())

            _make_manifest(project, {"hook_mode": "relative"})
            proc_rel = _run_sync("--project", str(project), "--apply")
            self.assertEqual(proc_rel.returncode, 0, msg=proc_rel.stderr.decode("utf-8"))
            self.assertFalse((project / ".agents" / "tools" / "code_map.py").exists())
            self.assertTrue(custom_tool.is_file())
            self.assertEqual(custom_tool.read_text(encoding="utf-8"), "# user custom tool\n")

    def test_missing_manifest_fails_fast(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proc = _run_sync("--project", tmp, "--check")
            self.assertEqual(proc.returncode, 2)
            self.assertIn("Manifest not found", proc.stderr.decode("utf-8"))

    def test_custom_harness_root_relative_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            project = base / "proj"
            harness = base / "harness"
            shutil.copytree(REPO_ROOT / "core", harness / "core")
            _write_text(harness / "VERSION", "9.9.9-test\n")
            _make_manifest(project, {"harness_dir": "vendor/vibe-core-41"})

            proc = _run_sync(
                "--project", str(project), "--harness-root", str(harness), "--apply", "--os", "darwin"
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode("utf-8"))
            hooks = json.loads((project / ".agents" / "hooks.json").read_text(encoding="utf-8"))
            cmd = hooks["vibe-core-41-guard"]["PreToolUse"][0]["hooks"][0]["command"]
            self.assertEqual(
                cmd,
                '"../vendor/vibe-core-41/core/hooks/run-hook.cmd" '
                "../vendor/vibe-core-41/core/hooks/guard_engine.py",
            )
            post_cmd = hooks["vibe-core-41-guard"]["PostToolUse"][0]["hooks"][0]["command"]
            self.assertEqual(
                post_cmd,
                '"../vendor/vibe-core-41/core/hooks/run-hook.cmd" '
                "../vendor/vibe-core-41/core/hooks/post_check.py",
            )
            agents_text = (project / "AGENTS.md").read_text(encoding="utf-8")
            self.assertIn("version=9.9.9-test", agents_text)

    def test_utf8_bom_json_inputs_and_bomless_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            manifest_path = project / ".vibe-core-41" / "manifest.json"
            managed_path = project / ".vibe-core-41" / ".managed-files.json"
            hooks_path = project / ".agents" / "hooks.json"

            for path in (manifest_path, managed_path, hooks_path):
                path.parent.mkdir(parents=True, exist_ok=True)

            _write_text(
                manifest_path,
                json.dumps(
                    {
                        "schema_version": 1,
                        "project_name": "bom-project",
                        "harness_dir": ".harness",
                        "hook_mode": "relative",
                        "rules": {"core": ["*"], "project": [".vibe-core-41/rules/*.md"]},
                        "skills": {"core": ["*"]},
                        "hooks": {"enabled": True},
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8-sig",
            )
            _write_text(
                managed_path,
                json.dumps(
                    {
                        "schema_version": 1,
                        "harness_version": "0.1.0-alpha",
                        "hook_mode": "relative",
                        "files": ["AGENTS.md", ".agents/hooks.json"],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8-sig",
            )
            _write_text(
                hooks_path,
                json.dumps(
                    {"bom-hook": {"enabled": True, "PreToolUse": []}},
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8-sig",
            )

            for path in (manifest_path, managed_path, hooks_path):
                self.assertTrue(path.read_bytes().startswith(b"\xef\xbb\xbf"), msg=str(path))

            proc_apply = _run_sync("--project", str(project), "--apply")
            self.assertEqual(
                proc_apply.returncode, 0, msg=proc_apply.stderr.decode("utf-8", errors="replace")
            )

            hooks = json.loads(hooks_path.read_text(encoding="utf-8"))
            self.assertIn("bom-hook", hooks)
            self.assertIn("vibe-core-41-guard", hooks)

            for out_path in (hooks_path, managed_path, project / "AGENTS.md"):
                raw = out_path.read_bytes()
                self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), msg=str(out_path))
                self.assertNotIn(b"\r", raw, msg=str(out_path))

            proc_check = _run_sync("--project", str(project), "--check")
            self.assertEqual(
                proc_check.returncode, 0, msg=proc_check.stdout.decode("utf-8", errors="replace")
            )

    def test_cursor_hooks_json_generation_unquoted_commands_and_zero_drift(self) -> None:
        cases = (
            (
                "copy",
                ".harness",
                "./.agents/hooks/run-hook.cmd ./.agents/hooks/guard_engine.py",
                "./.agents/hooks/run-hook.cmd ./.agents/hooks/post_check.py",
            ),
            (
                "relative",
                ".harness",
                ".harness/core/hooks/run-hook.cmd .harness/core/hooks/guard_engine.py",
                ".harness/core/hooks/run-hook.cmd .harness/core/hooks/post_check.py",
            ),
            (
                "relative",
                "vendor/vibe-core-41",
                "vendor/vibe-core-41/core/hooks/run-hook.cmd vendor/vibe-core-41/core/hooks/guard_engine.py",
                "vendor/vibe-core-41/core/hooks/run-hook.cmd vendor/vibe-core-41/core/hooks/post_check.py",
            ),
        )
        for hook_mode, harness_dir, expected_prefix, expected_post_prefix in cases:
            with self.subTest(hook_mode=hook_mode, harness_dir=harness_dir), tempfile.TemporaryDirectory() as tmp:
                project = Path(tmp)
                _make_manifest(project, {"hook_mode": hook_mode, "harness_dir": harness_dir})

                proc_apply = _run_sync("--project", str(project), "--apply")
                self.assertEqual(
                    proc_apply.returncode, 0, msg=proc_apply.stderr.decode("utf-8", errors="replace")
                )

                cursor_hooks_path = project / ".cursor" / "hooks.json"
                raw = cursor_hooks_path.read_bytes()
                self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
                self.assertNotIn(b"\r", raw)

                data = json.loads(raw.decode("utf-8"))
                self.assertEqual(data["version"], 1)
                self.assertEqual(
                    set(data["hooks"].keys()), {"beforeShellExecution", "preToolUse", "postToolUse"}
                )

                shell_hooks = data["hooks"]["beforeShellExecution"]
                self.assertEqual(len(shell_hooks), 1)
                self.assertEqual(
                    shell_hooks[0]["command"],
                    f"{expected_prefix} --harness grok-build --event before_shell_execution",
                )
                self.assertNotIn('"', shell_hooks[0]["command"])
                self.assertEqual(shell_hooks[0]["timeout"], 10)

                pre_tool_hooks = data["hooks"]["preToolUse"]
                self.assertEqual(len(pre_tool_hooks), 1)
                self.assertEqual(pre_tool_hooks[0]["matcher"], "Write|Edit|StrReplace|Delete")
                self.assertEqual(
                    pre_tool_hooks[0]["command"],
                    f"{expected_prefix} --harness grok-build --event pre_tool_use",
                )
                self.assertNotIn('"', pre_tool_hooks[0]["command"])
                self.assertEqual(pre_tool_hooks[0]["timeout"], 10)

                post_tool_hooks = data["hooks"]["postToolUse"]
                self.assertEqual(len(post_tool_hooks), 1)
                self.assertEqual(post_tool_hooks[0]["matcher"], "Write|Edit|StrReplace")
                self.assertEqual(
                    post_tool_hooks[0]["command"],
                    f"{expected_post_prefix} --harness grok-build",
                )
                self.assertNotIn('"', post_tool_hooks[0]["command"])
                self.assertEqual(post_tool_hooks[0]["timeout"], 5)

                managed = json.loads(
                    (project / ".vibe-core-41" / ".managed-files.json").read_text(encoding="utf-8")
                )
                self.assertIn(".cursor/hooks.json", managed["files"])

                proc_check = _run_sync("--project", str(project), "--check")
                self.assertEqual(
                    proc_check.returncode, 0, msg=proc_check.stdout.decode("utf-8", errors="replace")
                )

    def test_cursor_hooks_json_preserves_user_hooks_and_disables_managed_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            _make_manifest(project, {"hook_mode": "copy", "hooks": {"enabled": True}})
            cursor_hooks_path = project / ".cursor" / "hooks.json"
            user_shell = {"command": "./scripts/user-shell-check.sh", "timeout": 5}
            user_pre_tool = {"matcher": "Write", "command": "./scripts/user-write-check.sh", "timeout": 5}
            user_post_tool = {"matcher": "Write", "command": "./scripts/user-post-check.sh", "timeout": 5}
            other_event = [{"command": "./scripts/after-edit.sh"}]

            _write_text(
                cursor_hooks_path,
                json.dumps(
                    {
                        "version": 1,
                        "hooks": {
                            "beforeShellExecution": [user_shell],
                            "preToolUse": [user_pre_tool],
                            "postToolUse": [user_post_tool],
                            "afterFileEdit": other_event,
                        },
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8-sig",
            )
            self.assertTrue(cursor_hooks_path.read_bytes().startswith(b"\xef\xbb\xbf"))

            proc_enable = _run_sync("--project", str(project), "--apply")
            self.assertEqual(
                proc_enable.returncode, 0, msg=proc_enable.stderr.decode("utf-8", errors="replace")
            )

            raw_enabled = cursor_hooks_path.read_bytes()
            self.assertFalse(raw_enabled.startswith(b"\xef\xbb\xbf"))
            self.assertNotIn(b"\r", raw_enabled)
            enabled_data = json.loads(raw_enabled.decode("utf-8"))
            self.assertEqual(enabled_data["hooks"]["afterFileEdit"], other_event)
            self.assertEqual(enabled_data["hooks"]["beforeShellExecution"][0], user_shell)
            self.assertEqual(len(enabled_data["hooks"]["beforeShellExecution"]), 2)
            self.assertEqual(enabled_data["hooks"]["preToolUse"][0], user_pre_tool)
            self.assertEqual(len(enabled_data["hooks"]["preToolUse"]), 2)
            self.assertEqual(enabled_data["hooks"]["postToolUse"][0], user_post_tool)
            self.assertEqual(len(enabled_data["hooks"]["postToolUse"]), 2)
            self.assertIn("post_check.py", enabled_data["hooks"]["postToolUse"][1]["command"])
            self.assertTrue((project / ".agents" / "hooks" / "post_check.py").is_file())

            proc_check_enabled = _run_sync("--project", str(project), "--check")
            self.assertEqual(
                proc_check_enabled.returncode,
                0,
                msg=proc_check_enabled.stdout.decode("utf-8", errors="replace"),
            )

            _make_manifest(project, {"hook_mode": "copy", "hooks": {"enabled": False}})
            proc_disable = _run_sync("--project", str(project), "--apply")
            self.assertEqual(
                proc_disable.returncode, 0, msg=proc_disable.stderr.decode("utf-8", errors="replace")
            )

            self.assertTrue(cursor_hooks_path.is_file())
            disabled_data = json.loads(cursor_hooks_path.read_text(encoding="utf-8"))
            self.assertEqual(disabled_data["hooks"]["afterFileEdit"], other_event)
            self.assertEqual(disabled_data["hooks"]["beforeShellExecution"], [user_shell])
            self.assertEqual(disabled_data["hooks"]["preToolUse"], [user_pre_tool])
            self.assertEqual(disabled_data["hooks"]["postToolUse"], [user_post_tool])
            self.assertFalse((project / ".agents" / "hooks" / "post_check.py").exists())

            proc_check_disabled = _run_sync("--project", str(project), "--check")
            self.assertEqual(
                proc_check_disabled.returncode,
                0,
                msg=proc_check_disabled.stdout.decode("utf-8", errors="replace"),
            )


if __name__ == "__main__":
    unittest.main()
