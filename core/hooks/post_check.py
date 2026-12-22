"""PostToolUse auto-check hook for vibe-core-41.

Performs minimal-cost, single-file checks after file edits using only the
Python 3.9+ standard library (`-S` safe): syntax checks (`.py` via `ast.parse`,
`.json` via `json.loads`), code line-count limit, and high-confidence secret
detection with false-positive filters and strict raw-value masking.
Always exits 0; malformed stdin and unexpected errors fail open.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
from pathlib import Path
import re
import stat
import sys
from typing import Any

DEFAULT_MAX_LINES = 700
MAX_FILE_BYTES = 1_048_576
BINARY_PROBE_BYTES = 8192
MAX_SECRET_LINE_BYTES = 262_144

AGENT_DIR_NAMES = frozenset({".agents", ".agent", "_agents", "_agent"})
SKIP_EXTENSIONS = frozenset(
    {
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip",
        ".gz", ".tar", ".woff", ".woff2", ".ttf", ".exe", ".dll", ".so",
        ".dylib", ".pyc", ".map", ".lock",
    }
)
SKIP_FILENAMES = frozenset(
    {"package-lock.json", "pnpm-lock.yaml", "yarn.lock", "poetry.lock", "cargo.lock"}
)
SKIP_COMPOUND_SUFFIXES = (".min.js", ".min.css")
CODE_EXTENSIONS = frozenset(
    {
        ".py", ".ts", ".tsx", ".js", ".jsx", ".css", ".scss", ".html",
        ".go", ".rs", ".java", ".kt", ".swift", ".c", ".cpp", ".h",
        ".sh", ".ps1", ".sql",
    }
)
SECRET_SKIP_DIRS = frozenset(
    {
        "test", "tests", "spec", "specs", "fixture", "fixtures",
        "mock", "mocks", "example", "examples", "__tests__",
    }
)
SECRET_SKIP_FILENAMES = frozenset({".env.example", ".env.sample", ".env.template"})
PLACEHOLDER_SUBSTRINGS = (
    "example", "placeholder", "redacted", "dummy", "sample", "changeme",
    "your_", "your-", "xxxxx", "000000", "123456", "abcdef",
)
TEMPLATE_MARKERS = ("${", "$", "%", "{{", "<")

TOP_PATH_KEYS = ("file_path", "path")
TOOL_INPUT_PATH_KEYS = (
    "file_path", "path", "target_file", "filePath", "TargetFile", "Path", "notebook_path"
)
TOOL_CALL_ARG_PATH_KEYS = (
    "Path", "TargetFile", "path", "file_path", "filePath", "AbsolutePath"
)

SECRET_RULES: tuple[tuple[str, tuple[str, ...], re.Pattern[str], bool], ...] = (
    (
        "AWS Access Key",
        ("A3T", "AKIA", "ASIA", "ABIA", "ACCA"),
        re.compile(r"(?:A3T[A-Z0-9]|AKIA|ASIA|ABIA|ACCA)[A-Z2-7]{16}"),
        False,
    ),
    (
        "GitHub Token",
        ("ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_"),
        re.compile(r"(?:(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{36}|github_pat_[A-Za-z0-9_]{82})"),
        False,
    ),
    (
        "Slack Token",
        ("xox",),
        re.compile(r"xox(?:a|b|p|o|s|r)-(?:\d+-)+[A-Za-z0-9]+"),
        False,
    ),
    (
        "Google API Key",
        ("AIza",),
        re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
        False,
    ),
    (
        "OpenAI API Key",
        ("T3BlbkFJ",),
        re.compile(r"sk-(?:proj-)?[A-Za-z0-9_-]{10,}T3BlbkFJ[A-Za-z0-9_-]{10,}"),
        False,
    ),
    (
        "Anthropic API Key",
        ("sk-ant-",),
        re.compile(r"sk-ant-(?:api\d+-)?[A-Za-z0-9_-]{20,}"),
        False,
    ),
    (
        "Stripe Live Key",
        ("sk_live_",),
        re.compile(r"sk_live_[0-9a-zA-Z]{24,}"),
        False,
    ),
    (
        "HuggingFace Token",
        ("hf_",),
        re.compile(r"\bhf_[A-Za-z0-9]{30,}\b"),
        False,
    ),
    (
        "Private Key",
        ("-----",),
        re.compile(r"-----BEGIN[ A-Z0-9_-]{0,100}PRIVATE KEY(?: BLOCK)?-----", re.IGNORECASE),
        True,
    ),
)
ALL_SECRET_HINTS: tuple[str, ...] = tuple(
    dict.fromkeys(hint for _, hints, _, _ in SECRET_RULES for hint in hints)
)


def resolve_harness(payload: dict[str, Any], harness_arg: str = "auto") -> str:
    """Resolve effective output protocol from `--harness` and stdin payload."""
    if harness_arg in ("antigravity", "grok-build", "portable"):
        return harness_arg
    return "portable" if "hook_event_name" in payload else "antigravity"


def _first_non_empty_str(mapping: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _extract_raw_path(payload: dict[str, Any]) -> str:
    top = _first_non_empty_str(payload, TOP_PATH_KEYS)
    if top:
        return top
    tool_input = payload.get("tool_input")
    if isinstance(tool_input, dict):
        nested = _first_non_empty_str(tool_input, TOOL_INPUT_PATH_KEYS)
        if nested:
            return nested
    tool_call = payload.get("toolCall")
    if isinstance(tool_call, dict):
        args = tool_call.get("args")
        if isinstance(args, dict):
            return _first_non_empty_str(args, TOOL_CALL_ARG_PATH_KEYS)
    return ""


def _first_list_entry(payload: dict[str, Any], key: str) -> str:
    value = payload.get(key)
    if isinstance(value, list) and value and isinstance(value[0], str):
        return value[0].strip()
    return ""


def _resolve_base_dir(payload: dict[str, Any]) -> Path | None:
    raw_cwd = payload.get("cwd")
    candidates = (
        raw_cwd.strip() if isinstance(raw_cwd, str) else "",
        _first_list_entry(payload, "workspacePaths"),
        _first_list_entry(payload, "workspace_roots"),
        os.environ.get("CURSOR_PROJECT_DIR", "").strip(),
        _first_list_entry(payload, "workspace_paths"),
    )
    for raw in candidates:
        if raw:
            candidate = Path(raw)
            if candidate.is_dir():
                return candidate
    return None


def _default_cwd() -> Path:
    proc_cwd = Path.cwd()
    if proc_cwd.name in AGENT_DIR_NAMES and (proc_cwd.parent / ".vibe-core-41").is_dir():
        return proc_cwd.parent
    return proc_cwd


def _find_policy_ancestor(start: Path) -> Path | None:
    return next(
        (cur for cur in (start, *start.parents) if (cur / ".vibe-core-41" / "policy.json").is_file()),
        None,
    )


def load_post_check_policy(project_root: Path | None) -> tuple[bool, int]:
    """Load optional `post_check` settings from `.vibe-core-41/policy.json`."""
    if project_root is None:
        return True, DEFAULT_MAX_LINES
    policy_path = project_root / ".vibe-core-41" / "policy.json"
    if not policy_path.is_file():
        return True, DEFAULT_MAX_LINES
    try:
        data = json.loads(policy_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return True, DEFAULT_MAX_LINES
    if not isinstance(data, dict):
        return True, DEFAULT_MAX_LINES
    pc = data.get("post_check")
    if not isinstance(pc, dict):
        return True, DEFAULT_MAX_LINES
    enabled = pc.get("enabled") is not False
    raw_max = pc.get("max_lines")
    max_lines = (
        raw_max
        if isinstance(raw_max, int) and not isinstance(raw_max, bool) and raw_max > 0
        else DEFAULT_MAX_LINES
    )
    return enabled, max_lines


def _display_label(path: Path, project_root: Path | None) -> str:
    if project_root is not None:
        try:
            return path.resolve().relative_to(project_root.resolve()).as_posix()
        except (OSError, ValueError):
            pass
    return path.name


def _is_skipped_filename(path: Path) -> bool:
    name = path.name.lower()
    if name in SKIP_FILENAMES or name.endswith(SKIP_COMPOUND_SUFFIXES):
        return True
    return path.suffix.lower() in SKIP_EXTENSIONS


def _should_skip_secret_scan(path: Path, project_root: Path | None) -> bool:
    if path.name.lower() in SECRET_SKIP_FILENAMES:
        return True
    dir_parts = path.parts[:-1]
    if project_root is not None:
        try:
            dir_parts = path.resolve().relative_to(project_root.resolve()).parts[:-1]
        except (OSError, ValueError):
            pass
    return any(part.lower() in SECRET_SKIP_DIRS for part in dir_parts)


def _check_syntax(path: Path, text: str) -> list[str]:
    suffix = path.suffix.lower()
    if suffix == ".py":
        try:
            ast.parse(text, filename=str(path))
        except SyntaxError as exc:
            lineno = f"line {exc.lineno}: " if exc.lineno else ""
            return [f"Python syntax error ({lineno}{exc.msg or str(exc)})"]
        except ValueError as exc:
            return [f"Python syntax error ({exc})"]
    elif suffix == ".json":
        try:
            json.loads(text)
        except json.JSONDecodeError as exc:
            return [f"JSON syntax error (line {exc.lineno}, col {exc.colno}: {exc.msg})"]
    return []


def _check_line_count(path: Path, lines: list[str], max_lines: int) -> list[str]:
    if path.suffix.lower() in CODE_EXTENSIONS and len(lines) > max_lines:
        return [f"File has {len(lines)} lines (limit: {max_lines})"]
    return []


def _extract_value_span(line: str, start: int, end: int) -> str:
    quote: str | None = None
    open_idx = -1
    i, n = 0, len(line)
    while i < n:
        ch = line[i]
        if quote is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                if open_idx < start and end <= i:
                    return line[open_idx + 1 : i]
                quote = None
        elif ch in ('"', "'", "`"):
            quote = ch
            open_idx = i
        i += 1
    sep_idx = max(line.rfind("=", 0, start), line.rfind(":", 0, start))
    return line[sep_idx + 1 :] if sep_idx != -1 else line


def _mask_secret(value: str, *, is_private_key: bool) -> str:
    return (value[:5] if is_private_key else value[:4]) + "***"


def _check_secrets(lines: list[str]) -> list[str]:
    warnings: list[str] = []
    for lineno, line in enumerate(lines, start=1):
        if len(line) > MAX_SECRET_LINE_BYTES:
            continue
        if not line.isascii() and len(line.encode("utf-8")) > MAX_SECRET_LINE_BYTES:
            continue
        if not any(hint in line for hint in ALL_SECRET_HINTS):
            continue
        line_lower = line.lower()
        if any(placeholder in line_lower for placeholder in PLACEHOLDER_SUBSTRINGS):
            continue
        seen_labels: set[str] = set()
        for label, hints, pattern, is_pk in SECRET_RULES:
            if label in seen_labels:
                continue
            if is_pk:
                if "-----" not in line or "private key" not in line_lower:
                    continue
            elif not any(hint in line for hint in hints):
                continue
            for match in pattern.finditer(line):
                matched = match.group(0)
                if not is_pk and len(set(matched[-20:])) < 6:
                    continue
                span = _extract_value_span(line, match.start(), match.end())
                if any(marker in span for marker in TEMPLATE_MARKERS):
                    continue
                warnings.append(
                    f"Possible {label} detected at line {lineno} "
                    f"({_mask_secret(matched, is_private_key=is_pk)})"
                )
                seen_labels.add(label)
                break
    return warnings


def evaluate_post_check(payload: dict[str, Any]) -> tuple[str, list[str]]:
    """Run post-edit checks for the single target file referenced in payload."""
    error = payload.get("error")
    if isinstance(error, str) and error.strip():
        return "", []
    raw_path = _extract_raw_path(payload)
    if not raw_path:
        return "", []
    explicit_base = _resolve_base_dir(payload)
    target = Path(raw_path)
    if not target.is_absolute():
        target = (explicit_base if explicit_base is not None else _default_cwd()) / target
    if _is_skipped_filename(target):
        return "", []
    try:
        st = target.stat()
    except OSError:
        return "", []
    if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_FILE_BYTES:
        return "", []
    policy_root = _find_policy_ancestor(target.parent) or (
        _find_policy_ancestor(explicit_base) if explicit_base is not None else None
    )
    display_root = explicit_base or policy_root
    enabled, max_lines = load_post_check_policy(policy_root)
    if not enabled:
        return "", []
    try:
        raw_bytes = target.read_bytes()
    except OSError:
        return "", []
    if len(raw_bytes) > MAX_FILE_BYTES or b"\x00" in raw_bytes[:BINARY_PROBE_BYTES]:
        return "", []
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw_bytes.decode("utf-8", errors="replace")
    lines = text.splitlines()
    warnings = _check_syntax(target, text)
    warnings.extend(_check_line_count(target, lines, max_lines))
    if not _should_skip_secret_scan(target, display_root):
        warnings.extend(_check_secrets(lines))
    return _display_label(target, display_root), warnings


def format_output(
    label: str,
    warnings: list[str],
    harness: str,
    payload: dict[str, Any] | None = None,
) -> str | None:
    """Serialize post-check warnings for the target harness protocol."""
    if not warnings:
        return None if harness == "portable" else "{}\n"
    warning_block = f"[vibe-core-41 post-check] {label}\n" + "\n".join(
        f"- {item}" for item in warnings
    )
    if harness == "antigravity":
        existing = payload.get("result") if isinstance(payload, dict) else None
        if isinstance(existing, str) and existing.strip():
            combined = existing.rstrip("\n") + "\n\n" + warning_block
        else:
            combined = warning_block
        return json.dumps({"overwriteResult": combined}, ensure_ascii=False) + "\n"
    return json.dumps({"additional_context": warning_block}, ensure_ascii=False) + "\n"


def _emit(text: str) -> None:
    sys.stdout.buffer.write(text.encode("utf-8"))
    sys.stdout.buffer.flush()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run lightweight post-edit checks on a single file."
    )
    parser.add_argument(
        "--harness",
        choices=("auto", "antigravity", "grok-build", "portable"),
        default="auto",
        help="Target harness output protocol (default: auto).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    harness = "antigravity" if args.harness == "auto" else args.harness
    raw_text = ""
    try:
        raw_bytes = sys.stdin.buffer.read()
        try:
            raw_text = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError:
            raw_text = raw_bytes.decode("utf-8", errors="replace")
        if not raw_text.strip():
            if harness != "portable":
                _emit("{}\n")
            return 0
        payload = json.loads(raw_text)
        if not isinstance(payload, dict):
            if harness != "portable":
                _emit("{}\n")
            return 0
        harness = resolve_harness(payload, args.harness)
        label, warnings = evaluate_post_check(payload)
        output = format_output(label, warnings, harness, payload)
        if output is not None:
            _emit(output)
    except Exception:  # Fail-open by contract for workspace hooks.
        if args.harness == "auto" and '"hook_event_name"' in raw_text:
            harness = "portable"
        if harness != "portable":
            _emit("{}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
