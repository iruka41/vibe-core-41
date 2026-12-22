"""Remote pull/update CLI for vibe-core-41 using stdlib and git CLI only.

Fetches a central vibe-core-41 repository (default:
`https://github.com/iruka41/vibe-core-41.git`) into a temporary directory,
runs the fetched repository's `adapters/sync.py` against the target project,
records source metadata in `.vibe-core-41/manifest.json` on `--apply`, and safely
cleans up the temporary directory (including read-only `.git` files on Windows).
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from typing import Any

DEFAULT_REPO = "https://github.com/iruka41/vibe-core-41.git"
DEFAULT_REF = "main"
MANIFEST_REL = ".vibe-core-41/manifest.json"
_COMMIT_HASH_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")


class UpdateError(Exception):
    """Domain error mapped to exit code 2 without printing a traceback."""


def _git_env() -> dict[str, str]:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _chmod_writable(path: str | os.PathLike[str]) -> None:
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass


def _safe_rmtree(path: Path) -> None:
    """Remove a directory tree including Windows read-only `.git` files."""
    if not path.exists():
        return

    if sys.version_info >= (3, 12):

        def _on_exc(func: Any, target: str, _exc: BaseException) -> None:
            _chmod_writable(target)
            parent = os.path.dirname(target)
            if parent:
                _chmod_writable(parent)
            func(target)

        shutil.rmtree(path, onexc=_on_exc)
    else:

        def _on_err(func: Any, target: str, _exc_info: Any) -> None:
            _chmod_writable(target)
            parent = os.path.dirname(target)
            if parent:
                _chmod_writable(parent)
            func(target)

        shutil.rmtree(path, onerror=_on_err)


def _run_git(
    args: list[str],
    *,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd) if cwd is not None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_git_env(),
        check=False,
    )


def _format_git_failure(repo: str, ref: str, stderr_text: str) -> str:
    detail = stderr_text.strip() or "unknown git error"
    lower = detail.lower()
    hints = [
        "원격 저장소 접근을 확인하십시오:",
        "- 로컬 환경: Git 인증(자격 증명 관리자/SSH/토큰)과 저장소 URL·브랜치/태그를 확인하세요.",
        "- 원격 접근 확인: 기본 공개 저장소 `iruka41/vibe-core-41`의 네트워크·URL·브랜치/태그를 확인하세요. 비공개 포크 사용 시에만 읽기 권한 인증이 필요합니다.",
    ]
    if any(tok in lower for tok in ("authentication", "permission denied", "403", "401", "could not read username")):
        header = f"Git 인증 또는 권한 실패 (repo={repo}, ref={ref})."
    elif any(tok in lower for tok in ("not found", "does not appear to be a git repository", "could not resolve")):
        header = f"원격 저장소를 찾을 수 없거나 접근할 수 없습니다 (repo={repo}, ref={ref})."
    else:
        header = f"Git fetch/clone 실패 (repo={repo}, ref={ref})."
    return "\n".join([header, f"원인: {detail}", *hints])


def _is_local_repo_spec(repo: str) -> bool:
    if repo.startswith("file://"):
        return True
    try:
        return Path(repo).exists()
    except OSError:
        return False


def _fetch_harness(repo: str, ref: str, clone_dir: Path) -> None:
    if shutil.which("git") is None:
        raise UpdateError(
            "git CLI가 설치되어 있지 않습니다. Git을 설치하고 PATH에 추가한 뒤 다시 실행하세요."
        )

    is_sha = bool(_COMMIT_HASH_RE.match(ref))
    if not is_sha:
        proc = _run_git(["clone", "--depth", "1", "--branch", ref, "--single-branch", repo, str(clone_dir)])
        if proc.returncode == 0:
            return
        clone_err = proc.stderr.decode("utf-8", errors="replace")
    else:
        clone_err = ""

    # Fallback: shallow fetch for commit hashes (or refs not supported by --branch).
    _safe_rmtree(clone_dir)
    clone_dir.mkdir(parents=True, exist_ok=True)

    init_proc = _run_git(["init"], cwd=clone_dir)
    if init_proc.returncode != 0:
        raise UpdateError(
            _format_git_failure(repo, ref, init_proc.stderr.decode("utf-8", errors="replace"))
        )

    add_proc = _run_git(["remote", "add", "origin", repo], cwd=clone_dir)
    if add_proc.returncode != 0:
        raise UpdateError(
            _format_git_failure(repo, ref, add_proc.stderr.decode("utf-8", errors="replace"))
        )

    fetch_proc = _run_git(["fetch", "--depth", "1", "origin", ref], cwd=clone_dir)
    if fetch_proc.returncode == 0:
        co_proc = _run_git(["checkout", "--detach", "FETCH_HEAD"], cwd=clone_dir)
        if co_proc.returncode == 0:
            return
        raise UpdateError(
            _format_git_failure(repo, ref, co_proc.stderr.decode("utf-8", errors="replace"))
        )

    fetch_err = fetch_proc.stderr.decode("utf-8", errors="replace")

    # Local repositories may reject arbitrary SHA shallow fetch depending on server config.
    if _is_local_repo_spec(repo):
        local_fetch = _run_git(["fetch", "origin"], cwd=clone_dir)
        if local_fetch.returncode == 0:
            co_local = _run_git(["checkout", "--detach", ref], cwd=clone_dir)
            if co_local.returncode == 0:
                return
            fetch_err = co_local.stderr.decode("utf-8", errors="replace")

    raise UpdateError(_format_git_failure(repo, ref, clone_err or fetch_err))


def _load_raw_manifest(project_root: Path) -> dict[str, Any]:
    manifest_path = project_root / MANIFEST_REL
    if not manifest_path.is_file():
        raise UpdateError(
            f"대상 프로젝트에서 매니페스트를 찾지 못했습니다: {manifest_path}\n"
            "최초 도입 시 `.vibe-core-41/manifest.json`을 먼저 생성하세요."
        )
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpdateError(f"매니페스트 파싱 실패 ({manifest_path}): {exc}") from exc
    if not isinstance(raw, dict):
        raise UpdateError(f"매니페스트는 JSON 객체여야 합니다: {manifest_path}")
    return raw


def _write_manifest_metadata(
    project_root: Path,
    *,
    source_repo: str,
    source_ref: str,
    source_commit: str,
    vibe_core_41_version: str,
) -> None:
    manifest_path = project_root / MANIFEST_REL
    raw = _load_raw_manifest(project_root)
    raw["source_repo"] = source_repo
    raw["source_ref"] = source_ref
    raw["source_commit"] = source_commit
    raw["vibe_core_41_version"] = vibe_core_41_version
    raw["updated_at_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rendered = json.dumps(raw, ensure_ascii=False, indent=2) + "\n"
    with manifest_path.open("wb") as handle:
        handle.write(rendered.encode("utf-8"))


def _read_harness_version(clone_dir: Path) -> str:
    version_path = clone_dir / "VERSION"
    if version_path.is_file():
        return version_path.read_text(encoding="utf-8-sig").strip() or "0.0.0"
    return "0.0.0"


def _read_head_commit(clone_dir: Path) -> str:
    proc = _run_git(["rev-parse", "HEAD"], cwd=clone_dir)
    if proc.returncode != 0:
        raise UpdateError(
            _format_git_failure(str(clone_dir), "HEAD", proc.stderr.decode("utf-8", errors="replace"))
        )
    return proc.stdout.decode("utf-8", errors="replace").strip()


def _short_sha(sha: str) -> str:
    return sha[:7] if len(sha) >= 7 else (sha or "(none)")


def _emit_stdout(text: str) -> None:
    sys.stdout.buffer.write(text.encode("utf-8"))
    sys.stdout.buffer.flush()


def run_update(
    project_root: Path,
    *,
    repo_override: str | None,
    ref: str,
    mode: str,
) -> int:
    manifest = _load_raw_manifest(project_root)

    manifest_repo = manifest.get("source_repo")
    if repo_override and repo_override.strip():
        repo = repo_override.strip()
    elif isinstance(manifest_repo, str) and manifest_repo.strip():
        repo = manifest_repo.strip()
    else:
        repo = DEFAULT_REPO

    raw_hook_mode = manifest.get("hook_mode")
    if isinstance(raw_hook_mode, str) and raw_hook_mode in ("relative", "copy"):
        hook_mode = raw_hook_mode
    elif raw_hook_mode is None:
        hook_mode = "copy"
    else:
        raise UpdateError(
            f"manifest.json의 hook_mode 값이 올바르지 않습니다: '{raw_hook_mode}' ('relative' 또는 'copy')"
        )

    prev_version = str(manifest.get("vibe_core_41_version") or "(none)")
    prev_commit = str(manifest.get("source_commit") or "(none)")

    tmp_root = Path(tempfile.mkdtemp(prefix="vibe-core-41-update-"))
    clone_dir = tmp_root / "repo"
    try:
        _fetch_harness(repo, ref, clone_dir)
        new_version = _read_harness_version(clone_dir)
        new_commit = _read_head_commit(clone_dir)

        sync_script = clone_dir / "adapters" / "sync.py"
        if not sync_script.is_file():
            raise UpdateError(f"원격 저장소에 adapters/sync.py가 없습니다: {repo} ({ref})")

        sync_cmd = [
            sys.executable,
            "-S",
            str(sync_script),
            "--project",
            str(project_root),
            "--harness-root",
            str(clone_dir),
            "--hook-mode",
            hook_mode,
            f"--{mode}",
        ]
        sync_proc = subprocess.run(
            sync_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )

        sync_stdout = sync_proc.stdout.decode("utf-8", errors="replace").rstrip("\n")
        sync_stderr = sync_proc.stderr.decode("utf-8", errors="replace").rstrip("\n")
        if sync_stderr:
            sys.stderr.write(sync_stderr + "\n")
            sys.stderr.flush()

        if sync_proc.returncode == 0 and mode == "apply":
            _write_manifest_metadata(
                project_root,
                source_repo=repo,
                source_ref=ref,
                source_commit=new_commit,
                vibe_core_41_version=new_version,
            )

        summary_lines = [
            f"[vibe-core-41-update] mode={mode} hook_mode={hook_mode}",
            f"  repo:    {repo} ({ref})",
            f"  version: {prev_version} -> {new_version}",
            f"  commit:  {_short_sha(prev_commit)} -> {_short_sha(new_commit)} ({new_commit})",
        ]
        if sync_stdout:
            summary_lines.append("  sync:")
            for line in sync_stdout.splitlines():
                summary_lines.append(f"    {line}")
        if sync_proc.returncode == 0 and mode == "apply":
            summary_lines.append(f"  manifest: updated {MANIFEST_REL}")
        _emit_stdout("\n".join(summary_lines) + "\n")
        return sync_proc.returncode
    finally:
        _safe_rmtree(tmp_root)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Pull latest vibe-core-41 harness from Git and run adapters/sync.py."
    )
    parser.add_argument(
        "--project",
        default=".",
        help="Target project root directory (default: current directory).",
    )
    parser.add_argument(
        "--repo",
        default=None,
        help="Source Git URL or local path (default: manifest source_repo or official GitHub repo).",
    )
    parser.add_argument(
        "--ref",
        default=DEFAULT_REF,
        help="Branch, tag, or commit hash to pull (default: main).",
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview changes without modifying files (default).",
    )
    mode_group.add_argument(
        "--check",
        action="store_true",
        help="Exit 0 if up to date, 1 if drift or updates are pending.",
    )
    mode_group.add_argument(
        "--apply",
        action="store_true",
        help="Apply updates and record source metadata in .vibe-core-41/manifest.json.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.apply:
        mode = "apply"
    elif args.check:
        mode = "check"
    else:
        mode = "dry-run"

    project_root = Path(args.project).resolve()
    try:
        return run_update(
            project_root,
            repo_override=args.repo,
            ref=args.ref,
            mode=mode,
        )
    except UpdateError as exc:
        sys.stderr.write(f"[vibe-core-41-update] ERROR: {exc}\n")
        sys.stderr.flush()
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
