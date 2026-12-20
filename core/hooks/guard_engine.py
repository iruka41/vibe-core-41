"""Antigravity PreToolUse guard hook for vibe-core-41.

Reads a single JSON payload (protojson camelCase) from stdin, merges built-in
safety rules with an optional project `.vibe-core/policy.json`, and prints a
strict one-line JSON decision (`{"decision": "...", "reason": "..."}`) to
stdout. Always exits 0 so Antigravity honors explicit decisions and fails open
on malformed input.
"""

from __future__ import annotations

import fnmatch
import json
from pathlib import Path
import posixpath
import re
import sys
from typing import Any

FILE_WRITE_TOOLS = frozenset(
    {
        "write_file",
        "edit_file",
        "write_to_file",
        "replace_file_content",
        "multi_replace_file_content",
    }
)
COMMAND_TOOLS = frozenset({"run_command"})
AGENT_DIR_NAMES = frozenset({".agents", ".agent", "_agents", "_agent"})

BUILTIN_PROTECTED_PATHS = (".vibe-core-protected.txt",)
BUILTIN_GIT_PUSH_RE = re.compile(
    r"(?<!\w)git(?:\s+(?:-[A-Za-z]\s+\S+|--[a-zA-Z0-9-]+(?:=\S+)?))*\s+push(?!\w)",
    re.IGNORECASE,
)

PATH_ARG_KEYS = (
    "Path",
    "path",
    "TargetFile",
    "targetFile",
    "filePath",
    "file_path",
    "AbsolutePath",
    "absolutePath",
)
COMMAND_ARG_KEYS = ("CommandLine", "commandLine", "command", "cmd")


def _emit(decision: str, reason: str) -> None:
    payload = {"decision": decision, "reason": reason}
    raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    sys.stdout.buffer.write(raw)
    sys.stdout.buffer.flush()


def _warn(message: str) -> None:
    sys.stderr.write(f"[vibe-core guard_engine] {message}\n")
    sys.stderr.flush()


def _extract_tool_call(payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        tool_call = payload.get("tool_call")

    raw_name: Any = ""
    raw_args: Any = {}

    if isinstance(tool_call, dict):
        raw_name = tool_call.get("name", "")
        raw_args = tool_call.get("args")
        if raw_args is None:
            raw_args = tool_call.get("arguments")
    else:
        raw_name = payload.get("toolName") or payload.get("tool_name") or ""
        raw_args = payload.get("toolInput")
        if raw_args is None:
            raw_args = payload.get("tool_input")

    name = raw_name.strip().lower() if isinstance(raw_name, str) else ""
    args = raw_args if isinstance(raw_args, dict) else {}
    return name, args


def _first_non_empty_str(mapping: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _find_policy_ancestor(start: Path) -> Path | None:
    candidate = start
    for current in (candidate, *candidate.parents):
        if (current / ".vibe-core" / "policy.json").is_file():
            return current
    return None


def resolve_project_root(payload: dict[str, Any]) -> Path:
    """Resolve the project root directory from hook payload or process cwd."""
    workspace_paths = payload.get("workspacePaths")
    if isinstance(workspace_paths, list):
        existing_dirs: list[Path] = []
        for entry in workspace_paths:
            if not isinstance(entry, str) or not entry.strip():
                continue
            path = Path(entry)
            if path.is_dir():
                if (path / ".vibe-core" / "policy.json").is_file():
                    return path
                existing_dirs.append(path)
        if existing_dirs:
            return existing_dirs[0]

    raw_cwd = payload.get("cwd")
    if isinstance(raw_cwd, str) and raw_cwd.strip():
        cwd_path = Path(raw_cwd)
        if cwd_path.is_dir():
            found = _find_policy_ancestor(cwd_path)
            if found is not None:
                return found
            return cwd_path

    proc_cwd = Path.cwd()
    if proc_cwd.name in AGENT_DIR_NAMES and (proc_cwd.parent / ".vibe-core").is_dir():
        return proc_cwd.parent
    found = _find_policy_ancestor(proc_cwd)
    if found is not None:
        return found
    return proc_cwd


def _coerce_str_list(policy: dict[str, Any], *keys: str) -> list[str]:
    result: list[str] = []
    for key in keys:
        raw = policy.get(key)
        if raw is None:
            continue
        if not isinstance(raw, list):
            _warn(f"policy.json field '{key}' must be a list of strings; ignoring.")
            continue
        for item in raw:
            if isinstance(item, str) and item.strip():
                result.append(item.strip())
    return result


def load_policy(project_root: Path | None) -> dict[str, list[str]]:
    """Load optional `.vibe-core/policy.json` from project_root."""
    empty: dict[str, list[str]] = {
        "protected_paths": [],
        "deny_commands": [],
        "force_ask_commands": [],
        "ask_commands": [],
    }
    if project_root is None:
        return empty

    policy_path = project_root / ".vibe-core" / "policy.json"
    if not policy_path.is_file():
        return empty

    try:
        raw = policy_path.read_text(encoding="utf-8-sig")
        data = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        _warn(f"Failed to load {policy_path}: {exc}; falling back to built-in rules.")
        return empty

    if not isinstance(data, dict):
        _warn(f"Invalid policy format in {policy_path}: expected JSON object; ignoring.")
        return empty

    return {
        "protected_paths": _coerce_str_list(data, "protected_paths", "protectedPaths"),
        "deny_commands": _coerce_str_list(data, "deny_commands", "denyCommands"),
        "force_ask_commands": _coerce_str_list(data, "force_ask_commands", "forceAskCommands"),
        "ask_commands": _coerce_str_list(data, "ask_commands", "askCommands"),
    }


def _normalize_posix(raw_path: str) -> str:
    replaced = raw_path.strip().replace("\\", "/")
    normalized = posixpath.normpath(replaced)
    return normalized


def _fold_case(value: str) -> str:
    if sys.platform in ("win32", "darwin"):
        return value.lower()
    return value


def _compute_relative_path(norm_target: str, project_root: Path | None) -> str:
    if project_root is None:
        return norm_target

    norm_root = _normalize_posix(str(project_root))
    target_cmp = _fold_case(norm_target)
    root_cmp = _fold_case(norm_root).rstrip("/")
    if target_cmp == root_cmp:
        return "."
    if root_cmp and target_cmp.startswith(root_cmp + "/"):
        return norm_target[len(norm_root.rstrip("/")) + 1 :]

    # Resolve symlinks/casing only for absolute POSIX paths (e.g. macOS /var -> /private/var).
    if norm_target.startswith("/"):
        try:
            resolved_root = project_root.resolve()
            resolved_target = Path(norm_target).resolve()
            rel = resolved_target.relative_to(resolved_root)
            return _normalize_posix(str(rel))
        except (OSError, ValueError):
            pass

    return norm_target


def _matches_path_pattern(target_path: str, pattern: str, project_root: Path | None) -> bool:
    norm_target = _normalize_posix(target_path)
    norm_pattern = _normalize_posix(pattern)
    if norm_pattern.startswith("./"):
        norm_pattern = norm_pattern[2:]

    rel_target = _compute_relative_path(norm_target, project_root)
    if rel_target.startswith("./"):
        rel_target = rel_target[2:]

    full_cmp = _fold_case(norm_target)
    rel_cmp = _fold_case(rel_target)
    base_cmp = _fold_case(posixpath.basename(norm_target))
    pat_cmp = _fold_case(norm_pattern)

    if "/" not in pat_cmp:
        return fnmatch.fnmatchcase(base_cmp, pat_cmp) or fnmatch.fnmatchcase(rel_cmp, pat_cmp)

    return (
        rel_cmp == pat_cmp
        or full_cmp == pat_cmp
        or fnmatch.fnmatchcase(rel_cmp, pat_cmp)
        or fnmatch.fnmatchcase(full_cmp, "*/" + pat_cmp)
    )


def _compile_command_pattern(raw_command: str) -> re.Pattern[str]:
    tokens = raw_command.split()
    escaped = r"\s+".join(re.escape(token) for token in tokens)
    prefix = r"(?<!\w)" if raw_command[0].isalnum() or raw_command[0] == "_" else ""
    suffix = r"(?!\w)" if raw_command[-1].isalnum() or raw_command[-1] == "_" else ""
    return re.compile(f"{prefix}{escaped}{suffix}", re.IGNORECASE)


def evaluate_tool_call(
    payload: dict[str, Any], project_root: Path | None = None
) -> dict[str, str]:
    """Evaluate a PreToolUse payload against built-in and project policy rules."""
    resolved_root = project_root if project_root is not None else resolve_project_root(payload)
    policy = load_policy(resolved_root)

    tool_name, tool_args = _extract_tool_call(payload)

    if tool_name in FILE_WRITE_TOOLS:
        target_path = _first_non_empty_str(tool_args, PATH_ARG_KEYS)
        if target_path:
            for pattern in BUILTIN_PROTECTED_PATHS:
                if _matches_path_pattern(target_path, pattern, resolved_root):
                    return {
                        "decision": "deny",
                        "reason": (
                            f"Blocked by vibe-core-41 built-in rule: "
                            f"'{target_path}' matches protected path '{pattern}'."
                        ),
                    }
            for pattern in policy["protected_paths"]:
                if _matches_path_pattern(target_path, pattern, resolved_root):
                    return {
                        "decision": "deny",
                        "reason": (
                            f"Blocked by .vibe-core/policy.json: "
                            f"'{target_path}' matches protected path '{pattern}'."
                        ),
                    }

    if tool_name in COMMAND_TOOLS:
        command_line = _first_non_empty_str(tool_args, COMMAND_ARG_KEYS)
        if command_line:
            for raw_cmd in policy["deny_commands"]:
                if _compile_command_pattern(raw_cmd).search(command_line):
                    return {
                        "decision": "deny",
                        "reason": (
                            f"Blocked by .vibe-core/policy.json: "
                            f"command matches denied rule '{raw_cmd}'."
                        ),
                    }
            if BUILTIN_GIT_PUSH_RE.search(command_line):
                return {
                    "decision": "force_ask",
                    "reason": (
                        "Confirmation required by vibe-core-41 built-in rule: "
                        "'git push' requires explicit approval."
                    ),
                }
            for raw_cmd in policy["force_ask_commands"]:
                if _compile_command_pattern(raw_cmd).search(command_line):
                    return {
                        "decision": "force_ask",
                        "reason": (
                            f"Confirmation required by .vibe-core/policy.json: "
                            f"command matches force_ask rule '{raw_cmd}'."
                        ),
                    }
            for raw_cmd in policy["ask_commands"]:
                if _compile_command_pattern(raw_cmd).search(command_line):
                    return {
                        "decision": "ask",
                        "reason": (
                            f"Confirmation required by .vibe-core/policy.json: "
                            f"command matches ask rule '{raw_cmd}'."
                        ),
                    }

    return {"decision": "allow", "reason": "No guard rule matched."}


def main() -> int:
    try:
        raw_bytes = sys.stdin.buffer.read()
        raw_text = raw_bytes.decode("utf-8-sig")
        if not raw_text.strip():
            raise ValueError("empty stdin payload")
        payload = json.loads(raw_text)
        if not isinstance(payload, dict):
            raise ValueError("stdin JSON payload must be an object")
        result = evaluate_tool_call(payload)
        _emit(result["decision"], result["reason"])
    except Exception as exc:  # Fail-open by contract for workspace PreToolUse hooks.
        _warn(f"Invalid input or unexpected error ({exc}); failing open.")
        _emit("allow", f"guard_engine fail-open: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
