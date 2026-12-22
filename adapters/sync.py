"""Synchronize vibe-core-41 rules, skills, and hooks into a target project.

Standard-library-only CLI supporting `--dry-run` (default), `--apply`, and
`--check`. Tracks owned files in `.vibe-core-41/.managed-files.json` so existing
project-local skills and custom hook entries are never overwritten or deleted.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
from pathlib import Path
import posixpath
import re
import sys
from typing import Any

CORE_RULES_START = "<!-- vibe-core-41:core-rules:start -->"
CORE_RULES_END = "<!-- vibe-core-41:core-rules:end -->"
PROJECT_RULES_START = "<!-- vibe-core-41:project-rules:start -->"
PROJECT_RULES_END = "<!-- vibe-core-41:project-rules:end -->"
MANAGED_HEADER_PREFIX = "<!-- vibe-core-41:managed-header "

HOOK_KEY = "vibe-core-41-guard"
HOOK_MATCHER = (
    "write_file|edit_file|write_to_file|replace_file_content|"
    "multi_replace_file_content|run_command"
)
HOOK_TIMEOUT = 10
POST_CHECK_MATCHER = (
    "write_file|edit_file|write_to_file|replace_file_content|"
    "multi_replace_file_content"
)
POST_CHECK_TIMEOUT = 5
CURSOR_PRE_TOOL_MATCHER = "Write|Edit|StrReplace|Delete"
GROK_BUILD_POST_CHECK_MATCHER = "Write|Edit|StrReplace"

MANAGED_MANIFEST_REL = ".vibe-core-41/.managed-files.json"
MANIFEST_REL = ".vibe-core-41/manifest.json"
AGENTS_REL = "AGENTS.md"
HOOKS_JSON_REL = ".agents/hooks.json"
CURSOR_HOOKS_JSON_REL = ".cursor/hooks.json"
COPIED_HOOK_REL = ".agents/hooks/guard_engine.py"
COPIED_POST_CHECK_REL = ".agents/hooks/post_check.py"
COPIED_WRAPPER_REL = ".agents/hooks/run-hook.cmd"

IGNORED_COPY_NAMES = frozenset({"__pycache__", ".DS_Store"})
IGNORED_COPY_SUFFIXES = (".pyc", ".pyo", ".pyd")
GLOB_CHARS = frozenset({"*", "?", "["})


class SyncError(Exception):
    """Domain error mapped to exit code 2."""


def _normalize_lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _detect_os(override: str | None) -> str:
    if override in ("windows", "darwin", "linux"):
        return override
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "darwin"
    return "linux"


def _read_version(harness_root: Path) -> str:
    version_path = harness_root / "VERSION"
    if version_path.is_file():
        return version_path.read_text(encoding="utf-8").strip() or "0.0.0"
    return "0.0.0"


def _normalize_rel_posix(raw: str, *, field_name: str) -> str:
    cleaned = raw.strip().replace("\\", "/")
    if not cleaned:
        raise SyncError(f"manifest field '{field_name}' must not be empty.")
    if cleaned.startswith("/") or re.match(r"^[A-Za-z]:/", cleaned):
        raise SyncError(f"manifest field '{field_name}' must be a relative path: '{raw}'")
    normalized = posixpath.normpath(cleaned)
    while normalized.startswith("./"):
        normalized = normalized[2:]
    normalized = normalized.rstrip("/")
    if not normalized or normalized == "." or normalized == ".." or normalized.startswith("../"):
        raise SyncError(f"manifest field '{field_name}' escapes project root: '{raw}'")
    return normalized


def _load_manifest(project_root: Path) -> dict[str, Any]:
    manifest_path = project_root / MANIFEST_REL
    if not manifest_path.is_file():
        raise SyncError(f"Manifest not found: {manifest_path}")

    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SyncError(f"Failed to parse manifest {manifest_path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise SyncError(f"Manifest {manifest_path} must be a JSON object.")

    schema_version = raw.get("schema_version", 1)
    if not isinstance(schema_version, int) or isinstance(schema_version, bool):
        raise SyncError("manifest field 'schema_version' must be an integer.")

    project_name = raw.get("project_name", project_root.name)
    if not isinstance(project_name, str) or not project_name.strip():
        raise SyncError("manifest field 'project_name' must be a non-empty string.")

    harness_dir_raw = raw.get("harness_dir", ".harness")
    if not isinstance(harness_dir_raw, str):
        raise SyncError("manifest field 'harness_dir' must be a string.")
    harness_dir = _normalize_rel_posix(harness_dir_raw, field_name="harness_dir")

    hook_mode = raw.get("hook_mode", "relative")
    if hook_mode not in ("relative", "copy"):
        raise SyncError(
            f"manifest field 'hook_mode' must be 'relative' or 'copy', got '{hook_mode}'."
        )

    rules_raw = raw.get("rules", {})
    if not isinstance(rules_raw, dict):
        raise SyncError("manifest field 'rules' must be an object.")
    core_rules = rules_raw.get("core", ["*"])
    project_rules = rules_raw.get("project", [".vibe-core-41/rules/*.md"])
    if not _is_str_list(core_rules):
        raise SyncError("manifest field 'rules.core' must be a list of strings.")
    if not _is_str_list(project_rules):
        raise SyncError("manifest field 'rules.project' must be a list of strings.")

    skills_raw = raw.get("skills", {})
    if not isinstance(skills_raw, dict):
        raise SyncError("manifest field 'skills' must be an object.")
    core_skills = skills_raw.get("core", ["*"])
    if not _is_str_list(core_skills):
        raise SyncError("manifest field 'skills.core' must be a list of strings.")

    hooks_raw = raw.get("hooks", {})
    if not isinstance(hooks_raw, dict):
        raise SyncError("manifest field 'hooks' must be an object.")
    hooks_enabled = hooks_raw.get("enabled", True)
    if not isinstance(hooks_enabled, bool):
        raise SyncError("manifest field 'hooks.enabled' must be a boolean.")

    return {
        "schema_version": schema_version,
        "project_name": project_name.strip(),
        "harness_dir": harness_dir,
        "hook_mode": hook_mode,
        "rules": {"core": core_rules, "project": project_rules},
        "skills": {"core": core_skills},
        "hooks": {"enabled": hooks_enabled},
    }


def _is_str_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _matches_any_pattern(name: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def _collect_core_rules(harness_root: Path, patterns: list[str]) -> list[tuple[str, str]]:
    rules_dir = harness_root / "core" / "rules"
    if not rules_dir.is_dir():
        raise SyncError(f"Core rules directory not found: {rules_dir}")

    items: list[tuple[str, str]] = []
    for path in sorted(rules_dir.glob("*.md"), key=lambda p: p.name):
        if _matches_any_pattern(path.name, patterns) or _matches_any_pattern(path.stem, patterns):
            content = _normalize_lf(path.read_text(encoding="utf-8")).strip("\n")
            items.append((f"core/rules/{path.name}", content))
    return items


def _has_glob(pattern: str) -> bool:
    return any(ch in pattern for ch in GLOB_CHARS)


def _collect_project_rules(project_root: Path, specs: list[str]) -> list[tuple[str, str]]:
    seen: set[str] = set()
    items: list[tuple[str, str]] = []

    for raw_spec in specs:
        spec = _normalize_rel_posix(raw_spec, field_name="rules.project")
        if _has_glob(spec):
            matched = sorted(
                (p for p in project_root.glob(spec) if p.is_file()),
                key=lambda p: p.relative_to(project_root).as_posix(),
            )
            for path in matched:
                rel = path.relative_to(project_root).as_posix()
                if rel not in seen:
                    seen.add(rel)
                    content = _normalize_lf(path.read_text(encoding="utf-8")).strip("\n")
                    items.append((rel, content))
        else:
            path = project_root / spec
            if not path.is_file():
                raise SyncError(f"Explicit project rule file not found: {path}")
            rel = path.relative_to(project_root).as_posix()
            if rel not in seen:
                seen.add(rel)
                content = _normalize_lf(path.read_text(encoding="utf-8")).strip("\n")
                items.append((rel, content))
    return items


def _extract_existing_project_section(existing_text: str) -> str | None:
    normalized = _normalize_lf(existing_text)
    start_idx = normalized.find(PROJECT_RULES_START)
    end_idx = normalized.find(PROJECT_RULES_END)
    if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
        inner = normalized[start_idx + len(PROJECT_RULES_START) : end_idx]
        return inner.strip("\n")
    stripped = normalized.strip("\n")
    return stripped if stripped else None


def _render_rule_entries(entries: list[tuple[str, str]]) -> str:
    blocks = [f"<!-- source: {source} -->\n{body}" for source, body in entries]
    return "\n\n".join(blocks)


def _build_agents_md(
    version: str,
    core_rules: list[tuple[str, str]],
    project_rules: list[tuple[str, str]],
    existing_agents_path: Path,
) -> bytes:
    core_body = _render_rule_entries(core_rules)
    if not core_body:
        core_body = "<!-- 선택된 중앙 규칙이 없습니다. -->"

    if project_rules:
        project_body = _render_rule_entries(project_rules)
    elif existing_agents_path.is_file():
        existing_text = existing_agents_path.read_text(encoding="utf-8")
        preserved = _extract_existing_project_section(existing_text)
        project_body = (
            preserved
            if preserved is not None
            else "<!-- 프로젝트 전용 규칙을 이 영역에 작성하거나 .vibe-core-41/rules/*.md에 추가하세요. -->"
        )
    else:
        project_body = (
            "<!-- 프로젝트 전용 규칙을 이 영역에 작성하거나 .vibe-core-41/rules/*.md에 추가하세요. -->"
        )

    doc = (
        f"{MANAGED_HEADER_PREFIX}version={version} -->\n"
        "<!-- 이 파일은 adapters/sync.py가 생성합니다. 중앙 규칙 영역은 직접 수정하지 마세요. -->\n\n"
        f"{CORE_RULES_START}\n"
        f"{core_body}\n"
        f"{CORE_RULES_END}\n\n"
        f"{PROJECT_RULES_START}\n"
        f"{project_body}\n"
        f"{PROJECT_RULES_END}\n"
    )
    return _normalize_lf(doc).encode("utf-8")


def _should_skip_skill_path(rel_parts: tuple[str, ...]) -> bool:
    for part in rel_parts:
        if part in IGNORED_COPY_NAMES:
            return True
    name = rel_parts[-1]
    return name.endswith(IGNORED_COPY_SUFFIXES)


def _collect_core_skills(harness_root: Path, patterns: list[str]) -> dict[str, bytes]:
    skills_dir = harness_root / "core" / "skills"
    if not skills_dir.is_dir():
        raise SyncError(f"Core skills directory not found: {skills_dir}")

    desired: dict[str, bytes] = {}
    for entry in sorted(skills_dir.iterdir(), key=lambda p: p.name):
        if not entry.is_dir():
            continue
        if not (entry / "SKILL.md").is_file():
            continue
        if not _matches_any_pattern(entry.name, patterns):
            continue
        for file_path in sorted(entry.rglob("*"), key=lambda p: p.as_posix()):
            if not file_path.is_file():
                continue
            rel_inside = file_path.relative_to(entry)
            if _should_skip_skill_path(rel_inside.parts):
                continue
            dest_rel = f".agents/skills/{entry.name}/{rel_inside.as_posix()}"
            data = file_path.read_bytes()
            if file_path.suffix.lower() in (".md", ".txt", ".json", ".py", ".yaml", ".yml"):
                data = _normalize_lf(data.decode("utf-8")).encode("utf-8")
            desired[dest_rel] = data
    return desired


def _build_hooks_json(
    existing_hooks_path: Path,
    *,
    target_os: str,
    hook_mode: str,
    harness_dir: str,
    hooks_enabled: bool,
) -> bytes:
    existing_data: dict[str, Any] = {}
    if existing_hooks_path.is_file():
        try:
            loaded = json.loads(existing_hooks_path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SyncError(f"Failed to parse existing {existing_hooks_path}: {exc}") from exc
        if not isinstance(loaded, dict):
            raise SyncError(f"Existing {existing_hooks_path} must be a JSON object.")
        existing_data = loaded

    del target_os
    if hook_mode == "copy":
        command = '"./hooks/run-hook.cmd" ./hooks/guard_engine.py'
        post_command = '"./hooks/run-hook.cmd" ./hooks/post_check.py'
    else:
        command = (
            f'"../{harness_dir}/core/hooks/run-hook.cmd" '
            f"../{harness_dir}/core/hooks/guard_engine.py"
        )
        post_command = (
            f'"../{harness_dir}/core/hooks/run-hook.cmd" '
            f"../{harness_dir}/core/hooks/post_check.py"
        )

    existing_data[HOOK_KEY] = {
        "enabled": hooks_enabled,
        "PreToolUse": [
            {
                "matcher": HOOK_MATCHER,
                "hooks": [
                    {
                        "type": "command",
                        "command": command,
                        "timeout": HOOK_TIMEOUT,
                    }
                ],
            }
        ],
        "PostToolUse": [
            {
                "matcher": POST_CHECK_MATCHER,
                "hooks": [
                    {
                        "type": "command",
                        "command": post_command,
                        "timeout": POST_CHECK_TIMEOUT,
                    }
                ],
            }
        ],
    }

    rendered = json.dumps(existing_data, ensure_ascii=False, indent=2) + "\n"
    return _normalize_lf(rendered).encode("utf-8")


def _is_vibe_core_41_cursor_hook(entry: Any, script_name: str = "guard_engine.py") -> bool:
    if not isinstance(entry, dict):
        return False
    cmd = entry.get("command")
    return isinstance(cmd, str) and script_name in cmd and "--harness grok-build" in cmd


def _merge_cursor_hook_list(
    existing_entries: list[Any],
    managed_entry: dict[str, Any] | None,
    *,
    script_name: str = "guard_engine.py",
) -> list[Any]:
    merged: list[Any] = []
    inserted = False
    for entry in existing_entries:
        if _is_vibe_core_41_cursor_hook(entry, script_name=script_name):
            if managed_entry is not None and not inserted:
                merged.append(managed_entry)
                inserted = True
            continue
        merged.append(entry)
    if managed_entry is not None and not inserted:
        merged.append(managed_entry)
    return merged


def _build_cursor_hooks_json(
    existing_cursor_hooks_path: Path,
    *,
    hook_mode: str,
    harness_dir: str,
    hooks_enabled: bool,
) -> bytes:
    existing_data: dict[str, Any] = {}
    if existing_cursor_hooks_path.is_file():
        try:
            loaded = json.loads(existing_cursor_hooks_path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SyncError(f"Failed to parse existing {existing_cursor_hooks_path}: {exc}") from exc
        if not isinstance(loaded, dict):
            raise SyncError(f"Existing {existing_cursor_hooks_path} must be a JSON object.")
        existing_data = loaded

    existing_hooks = existing_data.get("hooks", {})
    if not isinstance(existing_hooks, dict):
        raise SyncError(
            f"Existing {existing_cursor_hooks_path} field 'hooks' must be a JSON object."
        )
    hooks_map: dict[str, Any] = dict(existing_hooks)

    for event_key in ("beforeShellExecution", "preToolUse", "postToolUse"):
        raw_list = hooks_map.get(event_key, [])
        if not isinstance(raw_list, list):
            raise SyncError(
                f"Existing {existing_cursor_hooks_path} field 'hooks.{event_key}' must be a JSON list."
            )

    if hooks_enabled:
        if hook_mode == "copy":
            prefix = "./.agents/hooks/run-hook.cmd ./.agents/hooks/guard_engine.py"
            post_prefix = "./.agents/hooks/run-hook.cmd ./.agents/hooks/post_check.py"
        else:
            prefix = (
                f"{harness_dir}/core/hooks/run-hook.cmd "
                f"{harness_dir}/core/hooks/guard_engine.py"
            )
            post_prefix = (
                f"{harness_dir}/core/hooks/run-hook.cmd "
                f"{harness_dir}/core/hooks/post_check.py"
            )
        shell_entry: dict[str, Any] | None = {
            "command": f"{prefix} --harness grok-build --event before_shell_execution",
            "timeout": HOOK_TIMEOUT,
        }
        pre_tool_entry: dict[str, Any] | None = {
            "matcher": CURSOR_PRE_TOOL_MATCHER,
            "command": f"{prefix} --harness grok-build --event pre_tool_use",
            "timeout": HOOK_TIMEOUT,
        }
        post_tool_entry: dict[str, Any] | None = {
            "matcher": GROK_BUILD_POST_CHECK_MATCHER,
            "command": f"{post_prefix} --harness grok-build",
            "timeout": POST_CHECK_TIMEOUT,
        }
    else:
        shell_entry = None
        pre_tool_entry = None
        post_tool_entry = None

    hooks_map["beforeShellExecution"] = _merge_cursor_hook_list(
        hooks_map.get("beforeShellExecution", []), shell_entry
    )
    hooks_map["preToolUse"] = _merge_cursor_hook_list(
        hooks_map.get("preToolUse", []), pre_tool_entry
    )
    hooks_map["postToolUse"] = _merge_cursor_hook_list(
        hooks_map.get("postToolUse", []), post_tool_entry, script_name="post_check.py"
    )

    if "version" not in existing_data:
        result: dict[str, Any] = {"version": 1}
        result.update(existing_data)
    else:
        result = dict(existing_data)
    result["hooks"] = hooks_map

    rendered = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    return _normalize_lf(rendered).encode("utf-8")


def _collect_core_tools(harness_root: Path) -> dict[str, bytes]:
    tools_dir = harness_root / "core" / "tools"
    if not tools_dir.is_dir():
        return {}
    desired: dict[str, bytes] = {}
    for tool_path in sorted(tools_dir.glob("*.py"), key=lambda p: p.name):
        if not tool_path.is_file():
            continue
        dest_rel = f".agents/tools/{tool_path.name}"
        desired[dest_rel] = _normalize_lf(tool_path.read_text(encoding="utf-8-sig")).encode(
            "utf-8"
        )
    return desired


def _load_previous_managed_files(project_root: Path) -> set[str]:
    managed_path = project_root / MANAGED_MANIFEST_REL
    if not managed_path.is_file():
        return set()
    try:
        data = json.loads(managed_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SyncError(f"Failed to parse {managed_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise SyncError(f"Invalid format in {managed_path}: expected JSON object.")
    files = data.get("files", [])
    if not _is_str_list(files):
        raise SyncError(f"Invalid 'files' field in {managed_path}: expected list of strings.")
    return set(files)


def _build_managed_manifest(
    version: str, hook_mode: str, managed_paths: list[str]
) -> bytes:
    payload = {
        "schema_version": 1,
        "harness_version": version,
        "hook_mode": hook_mode,
        "files": sorted(set(managed_paths)),
    }
    rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    return _normalize_lf(rendered).encode("utf-8")


def _is_ownership_guarded(rel_path: str) -> bool:
    return (
        rel_path.startswith(".agents/skills/")
        or rel_path.startswith(".agents/hooks/")
        or rel_path.startswith(".agents/tools/")
    )


def _write_bytes_lf(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        handle.write(data)


def _prune_empty_dirs(start_dir: Path, stop_root: Path) -> None:
    current = start_dir
    while current != stop_root and current.exists():
        if any(current.iterdir()):
            break
        current.rmdir()
        current = current.parent


def _compute_plan(
    project_root: Path,
    harness_root: Path,
    *,
    hook_mode_override: str | None,
    os_override: str | None,
) -> tuple[dict[str, str], dict[str, bytes], list[str], list[str]]:
    manifest = _load_manifest(project_root)
    version = _read_version(harness_root)
    hook_mode = hook_mode_override or manifest["hook_mode"]
    target_os = _detect_os(os_override)
    hooks_enabled = manifest["hooks"]["enabled"]

    previous_managed = _load_previous_managed_files(project_root)
    desired: dict[str, bytes] = {}

    core_rules = _collect_core_rules(harness_root, manifest["rules"]["core"])
    project_rules = _collect_project_rules(project_root, manifest["rules"]["project"])
    desired[AGENTS_REL] = _build_agents_md(
        version,
        core_rules,
        project_rules,
        project_root / AGENTS_REL,
    )

    desired.update(_collect_core_skills(harness_root, manifest["skills"]["core"]))

    desired[HOOKS_JSON_REL] = _build_hooks_json(
        project_root / HOOKS_JSON_REL,
        target_os=target_os,
        hook_mode=hook_mode,
        harness_dir=manifest["harness_dir"],
        hooks_enabled=hooks_enabled,
    )

    desired[CURSOR_HOOKS_JSON_REL] = _build_cursor_hooks_json(
        project_root / CURSOR_HOOKS_JSON_REL,
        hook_mode=hook_mode,
        harness_dir=manifest["harness_dir"],
        hooks_enabled=hooks_enabled,
    )

    if hook_mode == "copy" and hooks_enabled:
        guard_src = harness_root / "core" / "hooks" / "guard_engine.py"
        if not guard_src.is_file():
            raise SyncError(f"Guard hook script not found: {guard_src}")
        desired[COPIED_HOOK_REL] = _normalize_lf(guard_src.read_text(encoding="utf-8-sig")).encode(
            "utf-8"
        )

        post_check_src = harness_root / "core" / "hooks" / "post_check.py"
        if not post_check_src.is_file():
            raise SyncError(f"Post-check hook script not found: {post_check_src}")
        desired[COPIED_POST_CHECK_REL] = _normalize_lf(
            post_check_src.read_text(encoding="utf-8-sig")
        ).encode("utf-8")

        wrapper_src = harness_root / "core" / "hooks" / "run-hook.cmd"
        if not wrapper_src.is_file():
            raise SyncError(f"Hook wrapper script not found: {wrapper_src}")
        desired[COPIED_WRAPPER_REL] = _normalize_lf(
            wrapper_src.read_text(encoding="utf-8-sig")
        ).encode("utf-8")

    if hook_mode == "copy":
        desired.update(_collect_core_tools(harness_root))

    managed_files = sorted(desired.keys())
    desired[MANAGED_MANIFEST_REL] = _build_managed_manifest(version, hook_mode, managed_files)

    conflicts: list[str] = []
    actions: dict[str, str] = {}
    for rel_path in sorted(desired.keys()):
        dest = project_root / rel_path
        new_bytes = desired[rel_path]
        if not dest.exists():
            actions[rel_path] = "CREATE"
        else:
            current_bytes = dest.read_bytes()
            if current_bytes == new_bytes:
                actions[rel_path] = "UNCHANGED"
            else:
                if _is_ownership_guarded(rel_path) and rel_path not in previous_managed:
                    conflicts.append(rel_path)
                actions[rel_path] = "UPDATE"

    stale_deletes = sorted(
        rel
        for rel in previous_managed
        if rel not in desired and rel not in (AGENTS_REL, HOOKS_JSON_REL, CURSOR_HOOKS_JSON_REL)
    )
    for rel_path in stale_deletes:
        if (project_root / rel_path).exists():
            actions[rel_path] = "DELETE"

    return actions, desired, stale_deletes, conflicts


def run_sync(
    project_root: Path,
    harness_root: Path,
    *,
    mode: str,
    hook_mode_override: str | None = None,
    os_override: str | None = None,
) -> int:
    actions, desired, stale_deletes, conflicts = _compute_plan(
        project_root,
        harness_root,
        hook_mode_override=hook_mode_override,
        os_override=os_override,
    )

    if conflicts:
        conflict_list = ", ".join(conflicts)
        raise SyncError(
            "Ownership conflict: refusing to overwrite unmanaged existing file(s): "
            f"{conflict_list}"
        )

    for rel_path in sorted(actions.keys()):
        print(f"{actions[rel_path]:9s} {rel_path}")

    changed = [rel for rel, act in actions.items() if act != "UNCHANGED"]
    if mode == "dry-run":
        print(f"[dry-run] {len(changed)} change(s) planned; no files written.")
        return 0

    if mode == "check":
        if changed:
            print(f"[check] Drift detected in {len(changed)} file(s).")
            return 1
        print("[check] All managed files are up to date.")
        return 0

    for rel_path in sorted(desired.keys()):
        if actions[rel_path] in ("CREATE", "UPDATE"):
            _write_bytes_lf(project_root / rel_path, desired[rel_path])

    if os.name != "nt" and COPIED_WRAPPER_REL in desired:
        wrapper_dest = project_root / COPIED_WRAPPER_REL
        if wrapper_dest.is_file():
            os.chmod(wrapper_dest, 0o755)

    agents_root = project_root / ".agents"
    for rel_path in stale_deletes:
        target = project_root / rel_path
        if target.is_file():
            target.unlink()
            if _is_ownership_guarded(rel_path):
                _prune_empty_dirs(target.parent, agents_root)

    print(f"[apply] Applied {len(changed)} change(s).")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Synchronize vibe-core-41 central harness into a project."
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        help="Show planned changes without modifying files (default).",
    )
    mode_group.add_argument(
        "--apply",
        action="store_true",
        help="Apply planned changes and update .vibe-core-41/.managed-files.json.",
    )
    mode_group.add_argument(
        "--check",
        action="store_true",
        help="Exit 0 if up to date, 1 if drift or stale managed files exist.",
    )
    parser.add_argument(
        "--project",
        "--target",
        dest="project",
        default=".",
        help="Target project root directory (default: current directory).",
    )
    parser.add_argument(
        "--harness-root",
        dest="harness_root",
        default=str(Path(__file__).resolve().parent.parent),
        help="Path to vibe-core-41 root directory.",
    )
    parser.add_argument(
        "--hook-mode",
        choices=("relative", "copy"),
        default=None,
        help="Override manifest hook_mode ('relative' or 'copy').",
    )
    parser.add_argument(
        "--os",
        dest="target_os",
        choices=("windows", "darwin", "linux"),
        default=None,
        help="Accepted for CLI compatibility; hooks.json is now OS-agnostic.",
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
    harness_root = Path(args.harness_root).resolve()

    try:
        return run_sync(
            project_root,
            harness_root,
            mode=mode,
            hook_mode_override=args.hook_mode,
            os_override=args.target_os,
        )
    except SyncError as exc:
        sys.stderr.write(f"[vibe-core-41 sync] ERROR: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
