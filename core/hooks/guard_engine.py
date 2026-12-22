"""PreToolUse / beforeShellExecution guard hook for vibe-core-41.

Supports Antigravity native, Agent Plugins 1.1 portable, and Grok Build
(`.cursor/hooks.json`) protocols. Merges built-in file/Git/shell safety rules
with optional `.vibe-core-41/policy.json`, and emits protocol-specific stdout.
Always exits 0; malformed stdin fails open.
"""

from __future__ import annotations

import argparse
import base64
import fnmatch
import json
import os
from pathlib import Path
import posixpath
import re
import shlex
import subprocess
import sys
from typing import Any

FILE_WRITE_TOOLS = frozenset(
    {
        "write_file",
        "edit_file",
        "write_to_file",
        "replace_file_content",
        "multi_replace_file_content",
        "write",
        "edit",
        "strreplace",
        "delete",
    }
)
COMMAND_TOOLS = frozenset({"run_command", "shell", "bash"})
AGENT_DIR_NAMES = frozenset({".agents", ".agent", "_agents", "_agent"})
BUILTIN_PROTECTED_PATHS = (".vibe-core-41-protected.txt",)
PATH_ARG_KEYS = (
    "Path",
    "path",
    "TargetFile",
    "targetFile",
    "target_file",
    "filePath",
    "file_path",
    "AbsolutePath",
    "absolutePath",
)
COMMAND_ARG_KEYS = ("CommandLine", "commandLine", "command", "cmd")
PROFILE_PATH_KEYS = ("path", "from", "to")
PORTABLE_CONFIRM_PREFIX = "[Portable mode: confirmation required] "
GROK_PRE_TOOL_CONFIRM_PREFIX = "[Grok Build preToolUse: confirmation required] "
GROK_EVENT_NAMES = frozenset({"beforeShellExecution", "preToolUse"})

_ALLOW: dict[str, str] = {"decision": "allow", "reason": "No guard rule matched."}
DECISION_RANK = {"allow": 0, "ask": 1, "force_ask": 2, "deny": 3}
MAX_SHELL_DEPTH = 4
GIT_QUERY_TIMEOUT_SEC = 2.0
STATIC_PROTECTED_BRANCHES = frozenset({"main", "master"})

GIT_EXE_PATTERNS = ("git", "git.exe", "git.cmd", "git.bat")
POSIX_SHELL_EXES = frozenset({"sh", "bash", "zsh", "dash", "ash", "ksh"})
CMD_SHELL_EXES = frozenset({"cmd", "cmd.exe"})
PWSH_SHELL_EXES = frozenset({"powershell", "powershell.exe", "pwsh", "pwsh.exe"})
CD_COMMANDS = frozenset({"cd", "pushd", "set-location", "sl", "chdir"})

GIT_VALUE_GLOBAL_OPTS = frozenset(
    {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env"}
)
COMMIT_VALUE_OPTS = frozenset(
    {
        "-m", "--message", "-F", "--file", "-C", "--reuse-message", "-c", "--reedit-message",
        "--author", "--date", "-t", "--template", "--trailer", "--fixup", "--squash",
        "--pathspec-from-file", "--cleanup",
    }
)
BRANCH_VALUE_OPTS = frozenset(
    {
        "-u", "--set-upstream-to", "--points-at", "--merged", "--no-merged", "--contains",
        "--no-contains", "--sort", "--format", "--column", "--color",
    }
)
CHECKOUT_VALUE_OPTS = frozenset({"--conflict", "--pathspec-from-file", "-U", "--unified"})
PUSH_DENY_LONG_FLAGS = (
    "--force", "--force-with-lease", "--force-if-includes",
    "--delete", "--mirror", "--all", "--branches", "--tags", "--prune", "--no-verify",
)
PUSH_VALUE_LONG_OPTS = (
    ("--receive-pack", 6),
    ("--recurse-submodules", 6),
    ("--exec", 4),
    ("--push-option", 4),
)
_PUSH_DYNAMIC_CHARS = frozenset("$`%*?[{")
SUDO_VALUE_OPTS = frozenset({"-u", "-g", "-C", "-p", "-h", "-r", "-t", "-T", "-D"})
XARGS_VALUE_OPTS = frozenset({"-I", "-L", "-n", "-P", "-s", "-E", "-d", "-a", "-R"})

_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_WIN_PCT_VAR_RE = re.compile(r"%[^%]+%")
_GIT_HINT_RE = re.compile(r"(?<!\w)git(?:\.(?:exe|cmd|bat))?(?!\w)", re.IGNORECASE)
_OPERATOR_CHARS = frozenset(";&|()\n")


def _res(decision: str, reason: str) -> dict[str, str]:
    return {"decision": decision, "reason": reason}


def _stronger(current: dict[str, str], candidate: dict[str, str]) -> dict[str, str]:
    return candidate if DECISION_RANK.get(candidate["decision"], 0) > DECISION_RANK.get(current["decision"], 0) else current


def _is_long_abbrev(token: str, full_flag: str, min_len: int = 4) -> bool:
    opt = token.split("=", 1)[0]
    return opt.startswith("--") and len(opt) >= min_len and full_flag.startswith(opt)


def detect_protocol(payload: dict[str, Any]) -> str:
    """Detect hook protocol from stdin payload (`portable` vs `native`)."""
    return "portable" if "hook_event_name" in payload else "native"


def resolve_protocol(payload: dict[str, Any], harness_arg: str = "auto") -> str:
    """Resolve effective output protocol from CLI `--harness` and payload."""
    if harness_arg == "grok-build":
        return "grok-build"
    if harness_arg == "antigravity":
        return detect_protocol(payload)
    if payload.get("hook_event_name") in GROK_EVENT_NAMES:
        return "grok-build"
    return detect_protocol(payload)


def resolve_event(payload: dict[str, Any], event_arg: str = "auto") -> str:
    """Resolve effective hook event (`pre_tool_use` vs `before_shell_execution`)."""
    if event_arg in ("pre_tool_use", "before_shell_execution"):
        return event_arg
    hook_event = payload.get("hook_event_name")
    if hook_event in ("beforeShellExecution", "before_shell_execution"):
        return "before_shell_execution"
    if hook_event in ("preToolUse", "pre_tool_use"):
        return "pre_tool_use"
    if not isinstance(payload.get("tool_profile"), dict) and not _extract_tool_call(payload)[0]:
        raw_cmd = payload.get("command")
        if isinstance(raw_cmd, str) and raw_cmd.strip():
            return "before_shell_execution"
    return "pre_tool_use"


def _emit_line(text: str) -> None:
    sys.stdout.buffer.write(text.encode("utf-8"))
    sys.stdout.buffer.flush()


def _emit(decision: str, reason: str) -> None:
    _emit_line(json.dumps({"decision": decision, "reason": reason}, ensure_ascii=False) + "\n")


def format_output(result: dict[str, str], protocol: str, *, event: str = "auto") -> str | None:
    """Serialize an evaluation decision according to the detected protocol."""
    decision, reason = result["decision"], result["reason"]
    if protocol == "grok-build":
        if decision == "deny":
            return json.dumps({"permission": "deny", "user_message": reason, "agent_message": reason}, ensure_ascii=False) + "\n"
        if decision in ("force_ask", "ask"):
            if event == "before_shell_execution":
                return json.dumps({"permission": "ask", "user_message": reason, "agent_message": reason}, ensure_ascii=False) + "\n"
            msg = f"{GROK_PRE_TOOL_CONFIRM_PREFIX}{reason}"
            return json.dumps({"permission": "deny", "user_message": msg, "agent_message": msg}, ensure_ascii=False) + "\n"
        return json.dumps({"permission": "allow"}, ensure_ascii=False) + "\n"
    if protocol == "portable":
        if decision == "deny":
            return json.dumps({"decision": "deny", "reason": reason}, ensure_ascii=False) + "\n"
        if decision in ("force_ask", "ask"):
            return json.dumps({"decision": "deny", "reason": f"{PORTABLE_CONFIRM_PREFIX}{reason}"}, ensure_ascii=False) + "\n"
        return None
    return json.dumps({"decision": decision, "reason": reason}, ensure_ascii=False) + "\n"


def _warn(message: str) -> None:
    sys.stderr.write(f"[vibe-core-41 guard_engine] {message}\n")
    sys.stderr.flush()


def _first_non_empty_str(mapping: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _extract_tool_call(payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    tool_call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else payload.get("tool_call")
    if isinstance(tool_call, dict):
        raw_name = tool_call.get("name", "")
        raw_args = tool_call.get("args") if tool_call.get("args") is not None else tool_call.get("arguments")
    else:
        raw_name = payload.get("toolName") or payload.get("tool_name") or ""
        raw_args = payload.get("toolInput") if payload.get("toolInput") is not None else payload.get("tool_input")
    return (raw_name.strip().lower() if isinstance(raw_name, str) else ""), (raw_args if isinstance(raw_args, dict) else {})


def _extract_inspection_targets(payload: dict[str, Any], event: str = "auto") -> tuple[list[str], str]:
    """Extract target file paths and command line from event, tool_profile, or fallback."""
    if event == "before_shell_execution":
        raw_cmd = payload.get("command")
        return [], (raw_cmd.strip() if isinstance(raw_cmd, str) else "")

    tool_profile = payload.get("tool_profile")
    if isinstance(tool_profile, dict) and isinstance(tool_profile.get("name"), str) and tool_profile["name"].strip():
        profile_name = tool_profile["name"].strip().lower()
        p_in = tool_profile.get("input") if isinstance(tool_profile.get("input"), dict) else {}
        if profile_name == "file.modify":
            ops = p_in.get("operations") if isinstance(p_in.get("operations"), list) else []
            paths = [
                op[k].strip()
                for op in ops
                if isinstance(op, dict)
                for k in PROFILE_PATH_KEYS
                if isinstance(op.get(k), str) and op[k].strip()
            ]
            return paths, ""
        if profile_name == "shell":
            raw_cmd = p_in.get("command")
            return [], (raw_cmd.strip() if isinstance(raw_cmd, str) else "")
        return [], ""

    tool_name, tool_args = _extract_tool_call(payload)
    if not tool_name:
        raw_cmd = payload.get("command")
        if isinstance(raw_cmd, str) and raw_cmd.strip():
            return [], raw_cmd.strip()
    paths = []
    if tool_name in FILE_WRITE_TOOLS:
        target = _first_non_empty_str(tool_args, PATH_ARG_KEYS)
        if target:
            paths.append(target)
    command_line = _first_non_empty_str(tool_args, COMMAND_ARG_KEYS) if tool_name in COMMAND_TOOLS else ""
    return paths, command_line


def _find_policy_ancestor(start: Path) -> Path | None:
    return next((cur for cur in (start, *start.parents) if (cur / ".vibe-core-41" / "policy.json").is_file()), None)


def resolve_project_root(payload: dict[str, Any]) -> Path:
    """Resolve the project root directory from hook payload, env, or process cwd."""
    for key in ("workspacePaths", "workspace_paths", "workspace_roots"):
        ws = payload.get(key)
        if isinstance(ws, list):
            existing: list[Path] = []
            for entry in ws:
                if isinstance(entry, str) and entry.strip():
                    p = Path(entry)
                    if p.is_dir():
                        if (p / ".vibe-core-41" / "policy.json").is_file():
                            return p
                        existing.append(p)
            if existing:
                return existing[0]
    raw_cwd = payload.get("cwd")
    if isinstance(raw_cwd, str) and raw_cwd.strip() and Path(raw_cwd).is_dir():
        cwd_path = Path(raw_cwd)
        return _find_policy_ancestor(cwd_path) or cwd_path
    proc_cwd = Path.cwd()
    if proc_cwd.name in AGENT_DIR_NAMES and (proc_cwd.parent / ".vibe-core-41").is_dir():
        return proc_cwd.parent
    env_project_dir = os.environ.get("CURSOR_PROJECT_DIR", "").strip()
    if env_project_dir and Path(env_project_dir).is_dir():
        env_path = Path(env_project_dir)
        return _find_policy_ancestor(env_path) or env_path
    return _find_policy_ancestor(proc_cwd) or proc_cwd


def _coerce_str_list(policy: dict[str, Any], *keys: str) -> list[str]:
    result: list[str] = []
    for key in keys:
        raw = policy.get(key)
        if raw is None:
            continue
        if not isinstance(raw, list):
            _warn(f"policy.json field '{key}' must be a list of strings; ignoring.")
            continue
        result.extend(item.strip() for item in raw if isinstance(item, str) and item.strip())
    return result


def load_policy(project_root: Path | None) -> dict[str, list[str]]:
    """Load optional `.vibe-core-41/policy.json` from project_root."""
    empty: dict[str, list[str]] = {"protected_paths": [], "deny_commands": [], "force_ask_commands": [], "ask_commands": []}
    if project_root is None:
        return empty
    policy_path = project_root / ".vibe-core-41" / "policy.json"
    if not policy_path.is_file():
        return empty
    try:
        data = json.loads(policy_path.read_text(encoding="utf-8-sig"))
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
    return posixpath.normpath(raw_path.strip().replace("\\", "/"))


def _fold_case(value: str) -> str:
    return value.lower() if sys.platform in ("win32", "darwin") else value


def _compute_relative_path(norm_target: str, project_root: Path | None) -> str:
    if project_root is None:
        return norm_target
    norm_root = _normalize_posix(str(project_root))
    target_cmp, root_cmp = _fold_case(norm_target), _fold_case(norm_root).rstrip("/")
    if target_cmp == root_cmp:
        return "."
    if root_cmp and target_cmp.startswith(root_cmp + "/"):
        return norm_target[len(norm_root.rstrip("/")) + 1 :]
    # Resolve symlinks/casing only for absolute POSIX paths (e.g. macOS /var -> /private/var).
    if norm_target.startswith("/"):
        try:
            return _normalize_posix(str(Path(norm_target).resolve().relative_to(project_root.resolve())))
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
    full_cmp, rel_cmp = _fold_case(norm_target), _fold_case(rel_target)
    base_cmp, pat_cmp = _fold_case(posixpath.basename(norm_target)), _fold_case(norm_pattern)
    if "/" not in pat_cmp:
        return fnmatch.fnmatchcase(base_cmp, pat_cmp) or fnmatch.fnmatchcase(rel_cmp, pat_cmp)
    return rel_cmp == pat_cmp or full_cmp == pat_cmp or fnmatch.fnmatchcase(rel_cmp, pat_cmp) or fnmatch.fnmatchcase(full_cmp, "*/" + pat_cmp)


def _compile_command_pattern(raw_command: str) -> re.Pattern[str]:
    escaped = r"\s+".join(re.escape(token) for token in raw_command.split())
    prefix = r"(?<!\w)" if raw_command[0].isalnum() or raw_command[0] == "_" else ""
    suffix = r"(?!\w)" if raw_command[-1].isalnum() or raw_command[-1] == "_" else ""
    return re.compile(f"{prefix}{escaped}{suffix}", re.IGNORECASE)


def _prepare_shell_text(command: str) -> str:
    """Strip boundary shell comments and double unquoted Windows path backslashes."""
    out: list[str] = []
    quote: str | None = None
    i, n = 0, len(command)
    while i < n:
        ch = command[i]
        if quote is not None:
            out.append(ch)
            if quote == '"' and ch == "\\" and i + 1 < n:
                out.append(command[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
        elif ch == "#" and (i == 0 or command[i - 1] in " \t;&|()\r\n"):
            while i < n and command[i] != "\n":
                i += 1
            continue
        elif ch == "\\" and i + 1 < n:
            nxt, prev = command[i + 1], (command[i - 1] if i > 0 else "")
            if nxt.isalnum() or nxt in "_.-\\" or (nxt in " \t;&|()" and (prev.isalnum() or prev == ":")):
                out.append("\\\\")
            else:
                out.append(ch)
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _extract_substitutions(command: str) -> tuple[list[str], bool]:
    """Extract `$(...)` and backtick command substitutions outside single quotes."""
    subs: list[str] = []
    uncertain = False
    in_single = in_double = False
    i, n = 0, len(command)
    while i < n:
        ch = command[i]
        if not in_double and ch == "'":
            in_single = not in_single
        elif in_single:
            pass
        elif ch == "\\" and i + 1 < n and command[i + 1] in ("$", "`", '"', "\\", "'"):
            i += 2
            continue
        elif ch == '"':
            in_double = not in_double
        elif ch == "$" and i + 1 < n and command[i + 1] == "(":
            j, depth, sub_q = i + 2, 1, None
            while j < n and depth > 0:
                c = command[j]
                if sub_q == "'":
                    sub_q = None if c == "'" else sub_q
                elif sub_q == '"':
                    if c == "\\" and j + 1 < n:
                        j += 1
                    elif c == '"':
                        sub_q = None
                elif c == "\\" and j + 1 < n:
                    j += 1
                elif c in ("'", '"'):
                    sub_q = c
                elif c == "(":
                    depth += 1
                elif c == ")":
                    depth -= 1
                j += 1
            if depth == 0:
                subs.append(command[i + 2 : j - 1])
                i = j
                continue
            uncertain = True
            i += 2
            continue
        elif ch == "`":
            j, buf, closed = i + 1, [], False
            while j < n:
                c = command[j]
                if c == "\\" and j + 1 < n and command[j + 1] in ("`", "\\", "$"):
                    buf.append(command[j + 1])
                    j += 2
                    continue
                if c == "`":
                    closed = True
                    j += 1
                    break
                buf.append(c)
                j += 1
            if closed:
                subs.append("".join(buf))
                i = j
                continue
            uncertain = True
        i += 1
    return subs, uncertain


def _tokenize_shell(command: str) -> tuple[list[list[str]], bool]:
    lexer = shlex.shlex(_prepare_shell_text(command), posix=True, punctuation_chars=";&|()\n")
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        tokens = list(lexer)
    except ValueError:
        return [], True
    segments: list[list[str]] = []
    current: list[str] = []
    for tok in tokens:
        if tok and all(ch in _OPERATOR_CHARS for ch in tok):
            if current:
                segments.append(current)
                current = []
        else:
            current.append(tok)
    if current:
        segments.append(current)
    return segments, False


def _exe_basename(token: str) -> str:
    return posixpath.basename(token.replace("\\", "/")).lower()


def _is_git_executable(token: str) -> bool:
    name = _exe_basename(token)
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in GIT_EXE_PATTERNS)


def _is_dynamic_path(raw: str) -> bool:
    return (not raw) or raw == "-" or raw.startswith("~") or "$" in raw or "`" in raw or bool(_WIN_PCT_VAR_RE.search(raw))


def _resolve_dir(raw: str, base_dir: Path) -> Path:
    return Path(raw) if (_WIN_DRIVE_RE.match(raw) or raw.startswith("/")) else (base_dir / raw)


def _apply_cd_token(tokens: list[str], cwd: Path) -> tuple[Path, bool]:
    for tok in tokens[1:]:
        low = tok.lower()
        if low in ("/d", "-l", "-p", "-path", "-literalpath") or (tok.startswith("-") and low != "-"):
            continue
        return (cwd, True) if _is_dynamic_path(tok) else (_resolve_dir(tok, cwd), False)
    return cwd, True


def _run_git_symbolic_ref(cwd: Path, git_dir: Path | None, ref: str) -> str | None:
    cmd = ["git"] + (["--git-dir", str(git_dir)] if git_dir is not None else []) + ["symbolic-ref", "--short", "-q", ref]
    try:
        proc = subprocess.run(cmd, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=GIT_QUERY_TIMEOUT_SEC, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", errors="replace").strip() or None


class _GitGuardEvaluator:
    def __init__(self, initial_cwd: Path, *, allow_cloud_branch_push: bool = False) -> None:
        self.initial_cwd = initial_cwd
        self.allow_cloud_branch_push = allow_cloud_branch_push
        self._branch_cache: dict[tuple[str, str | None], tuple[str | None, frozenset[str]]] = {}

    def _repo_state(self, cwd: Path, git_dir: Path | None) -> tuple[str | None, frozenset[str]]:
        if not cwd.is_dir():
            return None, STATIC_PROTECTED_BRANCHES
        key = (str(cwd), str(git_dir) if git_dir is not None else None)
        if key in self._branch_cache:
            return self._branch_cache[key]
        branch = _run_git_symbolic_ref(cwd, git_dir, "HEAD")
        protected = set(STATIC_PROTECTED_BRANCHES)
        origin_head = _run_git_symbolic_ref(cwd, git_dir, "refs/remotes/origin/HEAD")
        if origin_head:
            protected.add(origin_head[len("origin/") :] if origin_head.startswith("origin/") else origin_head)
        result = (branch, frozenset(protected))
        self._branch_cache[key] = result
        return result

    def evaluate_command(self, command: str) -> dict[str, str]:
        return self._eval_string(command, self.initial_cwd, False, 0)

    def _eval_string(self, command: str, cwd: Path, cwd_uncertain: bool, depth: int) -> dict[str, str]:
        if depth > MAX_SHELL_DEPTH:
            return _res("force_ask", "Nested shell depth limit exceeded with a Git command.") if _GIT_HINT_RE.search(command) else _ALLOW
        best = _ALLOW
        subs, sub_uncertain = _extract_substitutions(command)
        for sub_cmd in subs:
            best = _stronger(best, self._eval_string(sub_cmd, cwd, cwd_uncertain, depth + 1))
        segments, tok_uncertain = _tokenize_shell(command)
        if (sub_uncertain or tok_uncertain) and _GIT_HINT_RE.search(command):
            best = _stronger(best, _res("force_ask", "Uncertain shell syntax containing Git; confirmation required."))
        cur_cwd, cur_uncertain = cwd, cwd_uncertain
        for seg in segments:
            result, cur_cwd, cur_uncertain = self._eval_segment(seg, cur_cwd, cur_uncertain, depth)
            best = _stronger(best, result)
        return best

    def _eval_segment(self, tokens: list[str], cwd: Path, cwd_uncertain: bool, depth: int) -> tuple[dict[str, str], Path, bool]:
        idx = 0
        while idx < len(tokens) and _ENV_ASSIGN_RE.match(tokens[idx]):
            idx += 1
        if idx >= len(tokens):
            return _ALLOW, cwd, cwd_uncertain
        cmd_tokens = tokens[idx:]
        exe = _exe_basename(cmd_tokens[0])

        if exe in CD_COMMANDS:
            new_cwd, new_uncertain = _apply_cd_token(cmd_tokens, cwd)
            return _ALLOW, new_cwd, new_uncertain

        if exe == "env":
            j = 1
            while j < len(cmd_tokens):
                tok = cmd_tokens[j]
                if tok in ("-u", "-C", "--unset", "--chdir") and j + 1 < len(cmd_tokens):
                    if tok in ("-C", "--chdir"):
                        cwd_uncertain = _is_dynamic_path(cmd_tokens[j + 1])
                        if not cwd_uncertain:
                            cwd = _resolve_dir(cmd_tokens[j + 1], cwd)
                    j += 2
                elif tok in ("-S", "--split-string") and j + 1 < len(cmd_tokens):
                    return self._eval_string(cmd_tokens[j + 1], cwd, cwd_uncertain, depth + 1), cwd, cwd_uncertain
                elif tok == "--":
                    j += 1
                    break
                elif tok.startswith("-") or _ENV_ASSIGN_RE.match(tok):
                    j += 1
                else:
                    break
            return (self._eval_segment(cmd_tokens[j:], cwd, cwd_uncertain, depth + 1)[0] if j < len(cmd_tokens) else _ALLOW), cwd, cwd_uncertain

        if exe == "command":
            j = 1
            while j < len(cmd_tokens) and cmd_tokens[j].startswith("-") and cmd_tokens[j] != "--":
                if "v" in cmd_tokens[j] or "V" in cmd_tokens[j]:
                    return _ALLOW, cwd, cwd_uncertain
                j += 1
            if j < len(cmd_tokens) and cmd_tokens[j] == "--":
                j += 1
            return (self._eval_segment(cmd_tokens[j:], cwd, cwd_uncertain, depth + 1)[0] if j < len(cmd_tokens) else _ALLOW), cwd, cwd_uncertain

        if exe in ("sudo", "timeout", "xargs"):
            j = 1
            val_opts = SUDO_VALUE_OPTS if exe == "sudo" else (XARGS_VALUE_OPTS if exe == "xargs" else frozenset())
            extra_opts = frozenset({"-k", "-s", "--kill-after", "--signal"}) if exe == "timeout" else frozenset()
            while j < len(cmd_tokens):
                tok = cmd_tokens[j]
                if tok == "--":
                    j += 1
                    break
                if (tok in val_opts or tok in extra_opts) and j + 1 < len(cmd_tokens):
                    j += 2
                elif tok.startswith("-"):
                    j += 1
                else:
                    break
            if exe == "timeout" and j < len(cmd_tokens):
                j += 1
            return (self._eval_segment(cmd_tokens[j:], cwd, cwd_uncertain, depth + 1)[0] if j < len(cmd_tokens) else _ALLOW), cwd, cwd_uncertain

        if exe in POSIX_SHELL_EXES or exe in {f"{s}.exe" for s in POSIX_SHELL_EXES}:
            for j in range(1, len(cmd_tokens)):
                tok = cmd_tokens[j]
                if tok == "--":
                    break
                if tok == "-c" or (tok.startswith("-") and not tok.startswith("--") and "c" in tok[1:]):
                    return (self._eval_string(cmd_tokens[j + 1], cwd, cwd_uncertain, depth + 1) if j + 1 < len(cmd_tokens) else _ALLOW), cwd, cwd_uncertain
            return _ALLOW, cwd, cwd_uncertain

        if exe in CMD_SHELL_EXES:
            for j in range(1, len(cmd_tokens)):
                if cmd_tokens[j].lower() in ("/c", "/k"):
                    rest = cmd_tokens[j + 1 :]
                    inner = rest[0] if len(rest) == 1 else " ".join(rest)
                    return (self._eval_string(inner, cwd, cwd_uncertain, depth + 1) if inner else _ALLOW), cwd, cwd_uncertain
            return _ALLOW, cwd, cwd_uncertain

        if exe in PWSH_SHELL_EXES:
            for j in range(1, len(cmd_tokens)):
                low = cmd_tokens[j].lower()
                if low in ("-c", "-cmd", "-command"):
                    inner = " ".join(cmd_tokens[j + 1 :])
                    return (self._eval_string(inner, cwd, cwd_uncertain, depth + 1) if inner else _ALLOW), cwd, cwd_uncertain
                if low in ("-e", "-enc", "-encodedcommand") and j + 1 < len(cmd_tokens):
                    try:
                        decoded = base64.b64decode(cmd_tokens[j + 1]).decode("utf-16le")
                    except (ValueError, UnicodeDecodeError):
                        return _res("force_ask", "Unable to decode PowerShell -EncodedCommand; confirmation required."), cwd, cwd_uncertain
                    return self._eval_string(decoded, cwd, cwd_uncertain, depth + 1), cwd, cwd_uncertain
            return _ALLOW, cwd, cwd_uncertain

        if _is_git_executable(cmd_tokens[0]):
            return self._eval_git(cmd_tokens[1:], cwd, cwd_uncertain), cwd, cwd_uncertain
        return _ALLOW, cwd, cwd_uncertain

    def _eval_git(self, args: list[str], cwd: Path, cwd_uncertain: bool) -> dict[str, str]:
        git_cwd, git_cwd_uncertain, git_dir, i = cwd, cwd_uncertain, None, 0
        while i < len(args):
            tok = args[i]
            if tok == "--":
                i += 1
                break
            if tok in GIT_VALUE_GLOBAL_OPTS:
                if i + 1 < len(args):
                    val = args[i + 1]
                    if tok == "-C":
                        git_cwd_uncertain = _is_dynamic_path(val)
                        if not git_cwd_uncertain:
                            git_cwd = _resolve_dir(val, git_cwd)
                    elif tok == "--git-dir":
                        git_cwd_uncertain = _is_dynamic_path(val)
                        if not git_cwd_uncertain:
                            git_dir = _resolve_dir(val, git_cwd)
                    i += 2
                    continue
                i += 1
                continue
            if tok.startswith("-C") and len(tok) > 2:
                val = tok[2:]
                git_cwd_uncertain = _is_dynamic_path(val)
                if not git_cwd_uncertain:
                    git_cwd = _resolve_dir(val, git_cwd)
            elif tok.startswith("--git-dir="):
                val = tok.split("=", 1)[1]
                git_cwd_uncertain = _is_dynamic_path(val)
                if not git_cwd_uncertain:
                    git_dir = _resolve_dir(val, git_cwd)
            elif tok.startswith("-"):
                pass
            else:
                break
            i += 1

        if i >= len(args):
            return _ALLOW
        subcmd, sub_args = args[i].lower(), args[i + 1 :]
        if subcmd == "push":
            return self._eval_push(sub_args, git_cwd, git_cwd_uncertain, git_dir)
        if subcmd == "commit":
            return self._eval_commit(sub_args, git_cwd, git_cwd_uncertain, git_dir)
        if subcmd == "reset":
            for tok in sub_args:
                if tok == "--":
                    break
                if _is_long_abbrev(tok, "--hard"):
                    return _res("deny", "Blocked by vibe-core-41 built-in rule: 'git reset --hard' is forbidden.")
            return _res("force_ask", "Confirmation required by vibe-core-41 built-in rule: 'git reset' needs approval.")
        if subcmd == "branch":
            return self._eval_branch(sub_args, git_cwd, git_dir)
        if subcmd in ("restore", "clean"):
            return _res("force_ask", f"Confirmation required by vibe-core-41 built-in rule: 'git {subcmd}' needs approval.")
        if subcmd == "checkout":
            return self._eval_checkout(sub_args)
        if subcmd == "merge":
            for tok in sub_args:
                if tok == "--":
                    break
                if tok == "--abort":
                    return _ALLOW
            return _res("force_ask", "Confirmation required by vibe-core-41 built-in rule: 'git merge' needs approval.")
        return _ALLOW

    def _eval_push(self, sub_args: list[str], cwd: Path, uncertain: bool, git_dir: Path | None) -> dict[str, str]:
        if not self.allow_cloud_branch_push:
            return _res("deny", "Blocked by vibe-core-41 built-in rule: 'git push' is forbidden.")
        after_dd = has_repo_opt = False
        repo_vals: list[str] = []
        positionals: list[str] = []
        j = 0
        while j < len(sub_args):
            tok = sub_args[j]
            if not after_dd and tok == "--":
                after_dd = True
            elif not after_dd and tok.startswith("--"):
                if any(_is_long_abbrev(tok, flag) for flag in PUSH_DENY_LONG_FLAGS):
                    return _res("deny", f"Blocked by vibe-core-41 built-in rule: 'git push {tok}' is forbidden.")
                if _is_long_abbrev(tok, "--repo", 5):
                    has_repo_opt = True
                    if "=" in tok:
                        repo_vals.append(tok.split("=", 1)[1])
                    elif j + 1 < len(sub_args):
                        repo_vals.append(sub_args[j + 1])
                        j += 1
                elif any(_is_long_abbrev(tok, opt, min_len) for opt, min_len in PUSH_VALUE_LONG_OPTS):
                    if "=" not in tok and j + 1 < len(sub_args):
                        j += 1
            elif not after_dd and tok.startswith("-") and tok != "-":
                short_flags = tok[1:]
                for pos, ch in enumerate(short_flags):
                    if ch in ("f", "d"):
                        return _res("deny", f"Blocked by vibe-core-41 built-in rule: 'git push -{ch}' is forbidden.")
                    if ch == "o":
                        if pos == len(short_flags) - 1 and j + 1 < len(sub_args):
                            j += 1
                        break
            else:
                positionals.append(tok)
            j += 1

        if has_repo_opt:
            remote_vals, refspecs = repo_vals, positionals
        else:
            remote_vals, refspecs = positionals[:1], positionals[1:]
        for item in (*remote_vals, *refspecs):
            if any(ch in _PUSH_DYNAMIC_CHARS for ch in item):
                return _res("deny", f"Blocked by vibe-core-41 built-in rule: dynamic or wildcard 'git push' argument '{item}' is forbidden.")
        if not refspecs:
            return _res("deny", "Blocked by vibe-core-41 built-in rule: explicit refspec required for 'git push' (e.g. 'git push -u origin <branch>').")
        if uncertain:
            return _res("deny", "Blocked by vibe-core-41 built-in rule: target repository for 'git push' is uncertain.")
        branch, protected = self._repo_state(cwd, git_dir)
        if branch is None:
            return _res("deny", "Blocked by vibe-core-41 built-in rule: 'git push' requires an attached branch (detached HEAD or unknown repo is forbidden).")
        protected_lower = {b.lower() for b in protected}
        for refspec in refspecs:
            if refspec.startswith("+"):
                return _res("deny", f"Blocked by vibe-core-41 built-in rule: force 'git push' refspec '{refspec}' is forbidden.")
            if refspec.startswith(":"):
                return _res("deny", f"Blocked by vibe-core-41 built-in rule: delete 'git push' refspec '{refspec}' is forbidden.")
            if refspec.startswith("^"):
                return _res("deny", f"Blocked by vibe-core-41 built-in rule: negative 'git push' refspec '{refspec}' is forbidden.")
            dst = refspec.split(":", 1)[1] if ":" in refspec else refspec
            if not dst:
                return _res("deny", f"Blocked by vibe-core-41 built-in rule: empty destination in 'git push' refspec '{refspec}' is forbidden.")
            if dst in ("HEAD", "@") or dst.upper() == "HEAD":
                dst = branch
            if dst.lower().startswith("refs/"):
                if not dst.startswith("refs/heads/"):
                    return _res("deny", f"Blocked by vibe-core-41 built-in rule: non-branch 'git push' ref '{refspec}' is forbidden.")
                dst = dst[len("refs/heads/") :]
                if dst in ("HEAD", "@") or dst.upper() == "HEAD":
                    dst = branch
            if not dst or dst.lower() in protected_lower:
                return _res("deny", f"Blocked by vibe-core-41 built-in rule: 'git push' to protected or invalid branch '{refspec}' is forbidden.")
        return _ALLOW

    def _eval_commit(self, sub_args: list[str], cwd: Path, uncertain: bool, git_dir: Path | None) -> dict[str, str]:
        j = 0
        while j < len(sub_args):
            tok = sub_args[j]
            if tok == "--":
                break
            if tok in COMMIT_VALUE_OPTS or (tok.startswith("-") and not tok.startswith("--") and len(tok) > 1 and tok[-1] in "mFCct"):
                j += 2
                continue
            if _is_long_abbrev(tok, "--amend"):
                return _res("deny", "Blocked by vibe-core-41 built-in rule: 'git commit --amend' is forbidden.")
            j += 1
        if uncertain:
            return _res("force_ask", "Target repository for 'git commit' is dynamic or uncertain; confirmation required.")
        branch, protected = self._repo_state(cwd, git_dir)
        if branch in protected:
            return _res("deny", f"Blocked by vibe-core-41 built-in rule: direct 'git commit' on protected branch '{branch}' is forbidden.")
        return _res("force_ask", "Confirmation required by vibe-core-41 built-in rule: 'git commit' needs approval.")

    def _eval_branch(self, sub_args: list[str], cwd: Path, git_dir: Path | None) -> dict[str, str]:
        has_delete = is_remote = after_dd = False
        targets: list[str] = []
        j = 0
        while j < len(sub_args):
            tok = sub_args[j]
            if not after_dd and tok == "--":
                after_dd = True
            elif not after_dd and tok in BRANCH_VALUE_OPTS:
                j += 2
                continue
            elif not after_dd and tok.startswith("--"):
                has_delete = has_delete or _is_long_abbrev(tok, "--delete")
                is_remote = is_remote or tok.split("=", 1)[0] == "--remotes"
            elif not after_dd and tok.startswith("-") and tok != "-":
                has_delete = has_delete or ("d" in tok[1:] or "D" in tok[1:])
                is_remote = is_remote or ("r" in tok[1:])
            else:
                targets.append(tok)
            j += 1
        if not has_delete:
            return _ALLOW
        _, protected = self._repo_state(cwd, git_dir)
        for target in targets:
            norm = target[len("refs/heads/") :] if target.startswith("refs/heads/") else target
            if is_remote and norm.startswith("origin/"):
                norm = norm[len("origin/") :]
            if norm in protected:
                return _res("deny", f"Blocked by vibe-core-41 built-in rule: deleting protected branch '{target}' is forbidden.")
        return _res("force_ask", "Confirmation required by vibe-core-41 built-in rule: branch deletion needs approval.")

    def _eval_checkout(self, sub_args: list[str]) -> dict[str, str]:
        has_new_branch = False
        positionals: list[str] = []
        j = 0
        while j < len(sub_args):
            tok = sub_args[j]
            if tok == "--":
                return _res("force_ask", "Confirmation required by vibe-core-41 built-in rule: 'git checkout --' overwrites files.")
            if tok in CHECKOUT_VALUE_OPTS:
                j += 2
                continue
            if tok in ("-f", "--force", "-p", "--patch", "-m", "--merge", "--ours", "--theirs", "-B"):
                return _res("force_ask", f"Confirmation required by vibe-core-41 built-in rule: 'git checkout {tok}' needs approval.")
            if tok in ("-b", "--orphan"):
                has_new_branch = True
            elif tok.startswith("-") and not tok.startswith("--") and tok != "-":
                if any(ch in tok[1:] for ch in "fpmB"):
                    return _res("force_ask", f"Confirmation required by vibe-core-41 built-in rule: 'git checkout {tok}' needs approval.")
                has_new_branch = has_new_branch or ("b" in tok[1:])
            elif not tok.startswith("--"):
                positionals.append(tok)
            j += 1
        if "." in positionals or (len(positionals) >= 2 and not has_new_branch):
            return _res("force_ask", "Confirmation required by vibe-core-41 built-in rule: file-level 'git checkout' needs approval.")
        return _ALLOW


def evaluate_tool_call(
    payload: dict[str, Any],
    project_root: Path | None = None,
    *,
    event: str = "auto",
    protocol: str = "native",
) -> dict[str, str]:
    """Evaluate a hook payload against built-in and project policy rules."""
    resolved_root = project_root if project_root is not None else resolve_project_root(payload)
    policy = load_policy(resolved_root)
    target_paths, command_line = _extract_inspection_targets(payload, event=event)

    for target_path in target_paths:
        for pattern in BUILTIN_PROTECTED_PATHS:
            if _matches_path_pattern(target_path, pattern, resolved_root):
                return _res("deny", f"Blocked by vibe-core-41 built-in rule: '{target_path}' matches protected path '{pattern}'.")
        for pattern in policy["protected_paths"]:
            if _matches_path_pattern(target_path, pattern, resolved_root):
                return _res("deny", f"Blocked by .vibe-core-41/policy.json: '{target_path}' matches protected path '{pattern}'.")

    best = _ALLOW
    if command_line:
        for field, decision in (("deny_commands", "deny"), ("force_ask_commands", "force_ask"), ("ask_commands", "ask")):
            verb = "Blocked" if decision == "deny" else "Confirmation required"
            for raw_cmd in policy[field]:
                if _compile_command_pattern(raw_cmd).search(command_line):
                    best = _stronger(best, _res(decision, f"{verb} by .vibe-core-41/policy.json: command matches rule '{raw_cmd}'."))
        best = _stronger(best, _GitGuardEvaluator(resolved_root, allow_cloud_branch_push=(protocol == "grok-build")).evaluate_command(command_line))
    return best


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Evaluate vibe-core-41 hook safety rules against stdin JSON."
    )
    parser.add_argument(
        "--harness",
        choices=("auto", "antigravity", "grok-build"),
        default="auto",
        help="Target harness output protocol (default: auto).",
    )
    parser.add_argument(
        "--event",
        choices=("auto", "pre_tool_use", "before_shell_execution"),
        default="auto",
        help="Hook event type for parsing and confirmation handling (default: auto).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    protocol = "grok-build" if args.harness == "grok-build" else "native"
    raw_text = ""
    try:
        raw_text = sys.stdin.buffer.read().decode("utf-8-sig")
        if not raw_text.strip():
            raise ValueError("empty stdin payload")
        payload = json.loads(raw_text)
        if not isinstance(payload, dict):
            raise ValueError("stdin JSON payload must be an object")
        protocol = resolve_protocol(payload, args.harness)
        event = resolve_event(payload, args.event)
        output = format_output(evaluate_tool_call(payload, event=event, protocol=protocol), protocol, event=event)
        if output is not None:
            _emit_line(output)
    except Exception as exc:  # Fail-open by contract for workspace hooks.
        if protocol == "native" and args.harness == "auto":
            if '"beforeShellExecution"' in raw_text or '"preToolUse"' in raw_text:
                protocol = "grok-build"
            elif '"hook_event_name"' in raw_text:
                protocol = "portable"
        _warn(f"Invalid input or unexpected error ({exc}); failing open.")
        if protocol == "grok-build":
            _emit_line(json.dumps({"permission": "allow"}, ensure_ascii=False) + "\n")
        elif protocol == "native":
            _emit("allow", f"guard_engine fail-open: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
