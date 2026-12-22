"""Offline unit tests for core/tools/vibe_core_41_update.py."""

from __future__ import annotations

import importlib.util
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
UPDATE_TOOL = REPO_ROOT / "core" / "tools" / "vibe_core_41_update.py"


def _load_update_module():
    spec = importlib.util.spec_from_file_location("vibe_core_41_update", UPDATE_TOOL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


updater = _load_update_module()


def _write_text(path: Path, text: str, *, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding=encoding, newline="\n") as handle:
        handle.write(text)


def _git(args: list[str], cwd: Path) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )
    return proc.stdout.decode("utf-8", errors="replace").strip()


def _init_mock_harness_repo(repo_dir: Path) -> tuple[str, str]:
    """Create a local git repo mirroring vibe-core-41 with v0.1.0 tag and v0.2.0 HEAD."""
    shutil.copytree(REPO_ROOT / "core", repo_dir / "core")
    shutil.copytree(REPO_ROOT / "adapters", repo_dir / "adapters")
    _write_text(repo_dir / "VERSION", "0.1.0-test\n")

    _git(["init", "-b", "main"], cwd=repo_dir)
    _git(["config", "user.email", "test@example.com"], cwd=repo_dir)
    _git(["config", "user.name", "Tester"], cwd=repo_dir)
    _git(["add", "."], cwd=repo_dir)
    _git(["commit", "-m", "v0.1.0"], cwd=repo_dir)
    _git(["tag", "v0.1.0"], cwd=repo_dir)
    sha_v1 = _git(["rev-parse", "HEAD"], cwd=repo_dir)

    _write_text(repo_dir / "VERSION", "0.2.0-test\n")
    _git(["add", "VERSION"], cwd=repo_dir)
    _git(["commit", "-m", "v0.2.0"], cwd=repo_dir)
    sha_v2 = _git(["rev-parse", "HEAD"], cwd=repo_dir)
    return sha_v1, sha_v2


def _run_update(*args: str, use_s: bool = False) -> subprocess.CompletedProcess[bytes]:
    cmd = [sys.executable]
    if use_s:
        cmd.append("-S")
    cmd.extend([str(UPDATE_TOOL), *args])
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


class VibeCoreUpdateTests(unittest.TestCase):
    def test_dry_run_apply_and_check_preserves_manifest_and_bom(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            harness_repo = base / "remote-harness"
            _sha_v1, sha_v2 = _init_mock_harness_repo(harness_repo)

            project = base / "target"
            manifest_path = project / ".vibe-core-41" / "manifest.json"
            manifest_path.parent.mkdir(parents=True)
            _write_text(
                manifest_path,
                json.dumps(
                    {
                        "schema_version": 1,
                        "project_name": "bom-target",
                        "harness_dir": ".harness",
                        "hook_mode": "copy",
                        "custom_flag": "keep-me",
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
            self.assertTrue(manifest_path.read_bytes().startswith(b"\xef\xbb\xbf"))

            proc_dry = _run_update(
                "--project", str(project), "--repo", str(harness_repo), "--dry-run", use_s=True
            )
            self.assertEqual(proc_dry.returncode, 0, msg=proc_dry.stderr.decode("utf-8", errors="replace"))
            self.assertFalse((project / "AGENTS.md").exists())
            self.assertIn("0.2.0-test", proc_dry.stdout.decode("utf-8"))

            proc_apply = _run_update(
                "--project", str(project), "--repo", str(harness_repo), "--apply", use_s=True
            )
            self.assertEqual(proc_apply.returncode, 0, msg=proc_apply.stderr.decode("utf-8", errors="replace"))
            self.assertTrue((project / ".agents" / "tools" / "vibe_core_41_update.py").is_file())
            self.assertTrue((project / ".agents" / "skills" / "vibe-core-41-update" / "SKILL.md").is_file())

            raw_manifest = manifest_path.read_bytes()
            self.assertFalse(raw_manifest.startswith(b"\xef\xbb\xbf"))
            self.assertNotIn(b"\r", raw_manifest)
            updated = json.loads(raw_manifest.decode("utf-8"))
            self.assertEqual(updated["hook_mode"], "copy")
            self.assertEqual(updated["custom_flag"], "keep-me")
            self.assertEqual(updated["source_repo"], str(harness_repo))
            self.assertEqual(updated["source_ref"], "main")
            self.assertEqual(updated["source_commit"], sha_v2)
            self.assertEqual(updated["vibe_core_41_version"], "0.2.0-test")
            self.assertTrue(updated["updated_at_utc"].endswith("Z"))

            proc_check_ok = _run_update(
                "--project", str(project), "--repo", str(harness_repo), "--check", use_s=True
            )
            self.assertEqual(proc_check_ok.returncode, 0, msg=proc_check_ok.stdout.decode("utf-8"))

            # Drift causes --check to exit 1.
            _write_text(project / ".agents" / "skills" / "vibe-core-41-update" / "SKILL.md", "tampered\n")
            proc_check_drift = _run_update(
                "--project", str(project), "--repo", str(harness_repo), "--check"
            )
            self.assertEqual(proc_check_drift.returncode, 1)

    def test_ref_tag_and_commit_hash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            harness_repo = base / "remote-harness"
            sha_v1, sha_v2 = _init_mock_harness_repo(harness_repo)

            project = base / "target"
            manifest_path = project / ".vibe-core-41" / "manifest.json"
            manifest_path.parent.mkdir(parents=True)
            manifest_path.write_text(
                json.dumps({"schema_version": 1, "project_name": "ref-test", "hook_mode": "copy"}),
                encoding="utf-8",
            )

            proc_tag = _run_update(
                "--project", str(project), "--repo", str(harness_repo), "--ref", "v0.1.0", "--apply"
            )
            self.assertEqual(proc_tag.returncode, 0, msg=proc_tag.stderr.decode("utf-8", errors="replace"))
            data_tag = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(data_tag["source_ref"], "v0.1.0")
            self.assertEqual(data_tag["source_commit"], sha_v1)
            self.assertEqual(data_tag["vibe_core_41_version"], "0.1.0-test")

            proc_sha = _run_update(
                "--project", str(project), "--repo", str(harness_repo), "--ref", sha_v2, "--apply"
            )
            self.assertEqual(proc_sha.returncode, 0, msg=proc_sha.stderr.decode("utf-8", errors="replace"))
            data_sha = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(data_sha["source_ref"], sha_v2)
            self.assertEqual(data_sha["source_commit"], sha_v2)
            self.assertEqual(data_sha["vibe_core_41_version"], "0.2.0-test")
            self.assertIn(sha_v1[:7], proc_sha.stdout.decode("utf-8"))
            self.assertIn(sha_v2[:7], proc_sha.stdout.decode("utf-8"))

    def test_manifest_source_repo_and_default_copy_hook_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            harness_repo = base / "remote-harness"
            _init_mock_harness_repo(harness_repo)

            project = base / "target"
            manifest_path = project / ".vibe-core-41" / "manifest.json"
            manifest_path.parent.mkdir(parents=True)
            manifest_path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "project_name": "default-copy",
                        "source_repo": str(harness_repo),
                    }
                ),
                encoding="utf-8",
            )

            proc = _run_update("--project", str(project), "--apply")
            self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode("utf-8", errors="replace"))
            self.assertIn("hook_mode=copy", proc.stdout.decode("utf-8"))
            self.assertTrue((project / ".agents" / "tools" / "vibe_core_41_update.py").is_file())
            self.assertTrue((project / ".agents" / "hooks" / "guard_engine.py").is_file())

    def test_invalid_repo_fails_cleanly_without_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            project = base / "target"
            manifest_path = project / ".vibe-core-41" / "manifest.json"
            manifest_path.parent.mkdir(parents=True)
            manifest_path.write_text(
                json.dumps({"schema_version": 1, "project_name": "bad-repo", "hook_mode": "copy"}),
                encoding="utf-8",
            )

            missing_repo = str(base / "does-not-exist-repo")
            proc = _run_update("--project", str(project), "--repo", missing_repo, "--apply")
            self.assertNotEqual(proc.returncode, 0)
            err = proc.stderr.decode("utf-8", errors="replace")
            self.assertNotIn("Traceback", err)
            self.assertIn("iruka41/vibe-core-41", err)

    def test_safe_rmtree_handles_readonly_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "ro-dir"
            target.mkdir()
            ro_file = target / "pack.idx"
            ro_file.write_text("readonly", encoding="utf-8")
            os.chmod(ro_file, stat.S_IREAD)
            updater._safe_rmtree(target)
            self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
