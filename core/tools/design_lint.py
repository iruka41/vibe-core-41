"""Pure-stdlib static anti-AI-slop design linter for UI source files.

Scans `.html`, `.css`, `.scss`, `.jsx`, `.tsx`, `.vue`, and `.svelte` files
without external packages or Node.js. Works under `python -S` / `python3 -S`,
reads UTF-8 BOM (`utf-8-sig`) safely, and runs warning-only (exit 0) by default
unless `--strict` is specified.
"""

from __future__ import annotations

import argparse
from collections import Counter
import colorsys
import fnmatch
import json
import os
from pathlib import Path
import posixpath
import re
import subprocess
import sys
from typing import Any

SUPPORTED_EXTENSIONS = frozenset({".html", ".css", ".scss", ".jsx", ".tsx", ".vue", ".svelte"})
IGNORED_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        "dist",
        "build",
        ".next",
        ".agents",
        ".agent",
        "_agents",
        "_agent",
        ".vibe-core-41",
        ".harness",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        "coverage",
        ".turbo",
        ".cache",
        "out",
    }
)

_COMMENT_STRIP_RE = re.compile(
    r"""(?P<string>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')"""
    r"""|(?P<block>/\*[\s\S]*?\*/)"""
    r"""|(?P<html_comment><!--[\s\S]*?-->)"""
    r"""|(?P<line>(?<!:)//[^\n]*)""",
)

_TRANSITION_ALL_CSS_RE = re.compile(
    r"""\b(?:transition|transitionProperty|transition-property)\s*:\s*["']?[^;\n}"']*\ball\b""",
    re.IGNORECASE,
)
_TRANSITION_ALL_TW_RE = re.compile(r"""(?<![\w-])transition-all(?![\w-])""")

_BG_CLIP_TEXT_RE = re.compile(
    r"""(?:(?:-webkit-)?background-clip\s*:\s*["']?text["']?|backgroundClip\s*:\s*["']text["']?|(?<![\w-])bg-clip-text(?![\w-]))""",
    re.IGNORECASE,
)
_TEXT_TRANSPARENT_RE = re.compile(
    r"""(?:(?:-webkit-)?text-fill-color\s*:\s*["']?transparent["']?|WebkitTextFillColor\s*:\s*["']transparent["']?|\bcolor\s*:\s*["']?transparent["']?|(?<![\w-])text-transparent(?![\w-]))""",
    re.IGNORECASE,
)

_GRADIENT_FUNC_RE = re.compile(
    r"""\b(?:linear|radial|conic)-gradient\s*\(([^;{}]*)\)""",
    re.IGNORECASE,
)
_RADIAL_GRADIENT_RE = re.compile(r"""\bradial-gradient\s*\(""", re.IGNORECASE)
_PURPLE_WORD_RE = re.compile(
    r"""\b(?:purple|rebeccapurple|blueviolet|indigo|violet|darkviolet|mediumpurple|plum|orchid|fuchsia|magenta|lavender)\b""",
    re.IGNORECASE,
)
_TW_PURPLE_GRAD_RE = re.compile(
    r"""(?<![\w-])(?:bg-gradient-to-[a-z]+|bg-linear-to-[a-z]+)(?![\w-])""",
    re.IGNORECASE,
)
_TW_PURPLE_STOP_RE = re.compile(
    r"""(?<![\w-])(?:from|via|to)-(?:purple|violet|indigo|fuchsia)(?:-\d{2,3})?(?![\w-])""",
    re.IGNORECASE,
)
_HEX_COLOR_RE = re.compile(r"""#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})\b""")
_RGB_COLOR_RE = re.compile(
    r"""rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})(?:\s*,\s*([0-9]*\.?[0-9]+))?\s*\)""",
    re.IGNORECASE,
)

_BOX_SHADOW_RE = re.compile(
    r"""\b(?:box-shadow|boxShadow)\s*:\s*["']?([^;\n}"']+)""",
    re.IGNORECASE,
)
_TW_SHADOW_ARBITRARY_RE = re.compile(r"""shadow-\[([^\]]+)\]""")
_SHADOW_NUM_RE = re.compile(
    r"""^\s*(-?\d+(?:\.\d+)?)(?:px)?\s+(-?\d+(?:\.\d+)?)(?:px)?\s+(\d+(?:\.\d+)?)(?:px)?""",
    re.IGNORECASE,
)

_HEADING_OPEN_RE = re.compile(r"""<h[1-3]\b""", re.IGNORECASE)
_UPPERCASE_RE = re.compile(
    r"""(?:(?<![\w-])uppercase(?![\w-])|text-transform\s*:\s*["']?uppercase["']?|textTransform\s*:\s*["']uppercase["']?)""",
    re.IGNORECASE,
)
_WIDE_TRACKING_RE = re.compile(
    r"""(?:(?<![\w-])tracking-(?:wider|widest)(?![\w-])|(?<![\w-])tracking-\[([^\]]+)\]|(?:letter-spacing|letterSpacing)\s*:\s*["']?([0-9]*\.?[0-9]+)(em|rem|px)["']?)""",
    re.IGNORECASE,
)
_CSS_EYEBROW_RULE_RE = re.compile(
    r"""(\.(?:eyebrow|kicker|overline)[^{]*)\{([^}]*)\}""",
    re.IGNORECASE,
)

_EMOJI_CHAR_RE = re.compile(r"""[\U0001F300-\U0001FAFF\u2600-\u27BF]""")
_EMOJI_CONTEXT_TAG_RE = re.compile(
    r"""<(button|h[1-6]|a)\b[^>]*>([\s\S]{0,200}?)</\1>""",
    re.IGNORECASE,
)
_ICON_CLASS_TAG_RE = re.compile(
    r"""<([a-zA-Z][\w-]*)\b[^>]*\b(?:class|className)\s*=\s*(?:"[^"]*\b(?:icon|badge)\b[^"]*"|'[^']*\b(?:icon|badge)\b[^']*')[^>]*>([^<]{0,80})</\1>""",
    re.IGNORECASE,
)

_OUTLINE_NONE_RE = re.compile(
    r"""(?:outline\s*:\s*["']?(?:none|0)["']?|(?<![\w-])outline-none(?![\w-]))""",
    re.IGNORECASE,
)
_FOCUS_REPLACEMENT_RE = re.compile(
    r"""(?:focus-visible|focus:ring|focus-visible:ring|focus:border|focus-visible:border|focus:shadow|box-shadow|boxShadow|(?<![\w-])ring-(?:\d|\[))""",
    re.IGNORECASE,
)
_CSS_RULE_BLOCK_RE = re.compile(r"""([^{}]+)\{([^{}]*)\}""")

_BUTTON_ARROW_RE = re.compile(
    r"""<(button|a)\b[^>]*>[\s\S]{0,200}?(?:→|&rarr;)(?:\s|</span>)*</\1>""",
    re.IGNORECASE,
)
_MIDDLEDOT_CHAIN_RE = re.compile(r"""\S\s*·\s*\S+\s*·\s*\S""")

_BORDER_LEFT_CSS_RE = re.compile(
    r"""\b(?:border-left|borderLeft)(?:-width|Width)?\s*:\s*["']?([0-9]*\.?[0-9]+)(px|rem)?\b""",
    re.IGNORECASE,
)
_BORDER_LEFT_TW_RE = re.compile(
    r"""(?<![\w-])border-l-(?:([48])|\[([0-9]*\.?[0-9]+)px\])(?![\w-])"""
)
_RADIUS_RE = re.compile(
    r"""(?:border-radius|borderRadius|(?<![\w-])rounded(?:-[a-z0-9\[\]]+)?(?![\w-]))""",
    re.IGNORECASE,
)
_TAG_ATTR_RE = re.compile(r"""<[a-zA-Z][\w-]*\b[^>]*>""")


class DesignLintError(Exception):
    """Domain error mapped to exit code 2."""


def _line_number(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _strip_comments(text: str) -> str:
    def _replace(match: re.Match[str]) -> str:
        if match.group("string") is not None:
            return match.group("string")
        for grp in ("block", "html_comment"):
            val = match.group(grp)
            if val is not None:
                return "\n" * val.count("\n")
        return ""

    return _COMMENT_STRIP_RE.sub(_replace, text)


def _normalize_posix(raw: str) -> str:
    cleaned = raw.strip().replace("\\", "/")
    normalized = posixpath.normpath(cleaned)
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized


def _hex_to_rgb(hex_str: str) -> tuple[int, int, int]:
    if len(hex_str) == 3:
        hex_str = "".join(ch * 2 for ch in hex_str)
    return int(hex_str[0:2], 16), int(hex_str[2:4], 16), int(hex_str[4:6], 16)


def _rgb_hsl(r: int, g: int, b: int) -> tuple[float, float, float]:
    h, light, sat = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
    return h * 360.0, sat, light


def _is_purple_color(text: str) -> bool:
    if _PURPLE_WORD_RE.search(text):
        return True
    for match in _HEX_COLOR_RE.finditer(text):
        r, g, b = _hex_to_rgb(match.group(1))
        hue, sat, light = _rgb_hsl(r, g, b)
        if 230.0 <= hue <= 310.0 and sat >= 0.35 and 0.18 <= light <= 0.85:
            return True
    for match in _RGB_COLOR_RE.finditer(text):
        r, g, b = int(match.group(1)), int(match.group(2)), int(match.group(3))
        if max(r, g, b) > 255:
            continue
        hue, sat, light = _rgb_hsl(r, g, b)
        if 230.0 <= hue <= 310.0 and sat >= 0.35 and 0.18 <= light <= 0.85:
            return True
    return False


def _has_saturated_color(text: str) -> bool:
    if _PURPLE_WORD_RE.search(text) or re.search(
        r"""\b(?:cyan|aqua|magenta|fuchsia|lime|neon|blue|pink|teal|red|orange)\b""",
        text,
        re.IGNORECASE,
    ):
        return True
    for match in _HEX_COLOR_RE.finditer(text):
        r, g, b = _hex_to_rgb(match.group(1))
        _, sat, light = _rgb_hsl(r, g, b)
        if sat >= 0.35 and 0.15 <= light <= 0.88:
            return True
    for match in _RGB_COLOR_RE.finditer(text):
        r, g, b = int(match.group(1)), int(match.group(2)), int(match.group(3))
        alpha_raw = match.group(4)
        alpha = float(alpha_raw) if alpha_raw is not None else 1.0
        if max(r, g, b) > 255 or alpha < 0.25:
            continue
        _, sat, light = _rgb_hsl(r, g, b)
        if sat >= 0.35 and 0.15 <= light <= 0.88:
            return True
    return False


def _split_shadow_layers(value: str) -> list[str]:
    layers: list[str] = []
    depth = 0
    start = 0
    for idx, ch in enumerate(value):
        if ch == "(":
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
        elif ch == "," and depth == 0:
            layers.append(value[start:idx])
            start = idx + 1
    layers.append(value[start:])
    return layers


def _is_neon_shadow_value(value: str) -> bool:
    for layer in _split_shadow_layers(value):
        cleaned = re.sub(r"""\binset\b""", "", layer, flags=re.IGNORECASE)
        m = _SHADOW_NUM_RE.match(cleaned)
        if not m:
            continue
        x_off = float(m.group(1))
        y_off = float(m.group(2))
        blur = float(m.group(3))
        if x_off == 0.0 and y_off == 0.0 and blur >= 12.0 and _has_saturated_color(cleaned):
            return True
    return False


def _has_wide_tracking(text: str) -> bool:
    for m in _WIDE_TRACKING_RE.finditer(text):
        arb = m.group(1)
        num_s = m.group(2)
        unit = m.group(3)
        if arb is not None:
            arb_m = re.match(r"""([0-9]*\.?[0-9]+)(em|rem|px)""", arb.strip(), re.IGNORECASE)
            if not arb_m:
                continue
            val = float(arb_m.group(1))
            u = arb_m.group(2).lower()
            if (u in ("em", "rem") and val >= 0.08) or (u == "px" and val >= 1.2):
                return True
        elif num_s is not None and unit is not None:
            val = float(num_s)
            u = unit.lower()
            if (u in ("em", "rem") and val >= 0.08) or (u == "px" and val >= 1.2):
                return True
        else:
            return True
    return False


def _load_policy_exceptions(project_root: Path) -> tuple[set[str], list[str]]:
    policy_path = project_root / ".vibe-core-41" / "policy.json"
    if not policy_path.is_file():
        return set(), []
    try:
        raw = json.loads(policy_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        sys.stderr.write(f"[design_lint] WARNING: failed to load {policy_path}: {exc}\n")
        return set(), []
    if not isinstance(raw, dict):
        return set(), []
    section = raw.get("design_lint")
    if not isinstance(section, dict):
        return set(), []
    ignore_rules = {
        item.strip()
        for item in section.get("ignore_rules", [])
        if isinstance(item, str) and item.strip()
    }
    ignore_paths = [
        _normalize_posix(item)
        for item in section.get("ignore_paths", [])
        if isinstance(item, str) and item.strip()
    ]
    return ignore_rules, ignore_paths


def _is_ignored_path(rel_path: str, ignore_paths: list[str]) -> bool:
    for pattern in ignore_paths:
        if fnmatch.fnmatchcase(rel_path, pattern):
            return True
        if "/" not in pattern and fnmatch.fnmatchcase(posixpath.basename(rel_path), pattern):
            return True
    return False


def _collect_all_files(project_root: Path) -> list[str]:
    if not project_root.is_dir():
        raise DesignLintError(f"Project directory not found: {project_root}")
    collected: list[str] = []
    for dirpath, dirnames, filenames in os.walk(project_root):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS)
        base = Path(dirpath)
        for filename in sorted(filenames):
            ext = os.path.splitext(filename)[1].lower()
            if ext in SUPPORTED_EXTENSIONS:
                collected.append((base / filename).relative_to(project_root).as_posix())
    return sorted(collected)


def _collect_changed_files(project_root: Path) -> list[str]:
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain", "-uall"],
            cwd=str(project_root),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
    except OSError as exc:
        raise DesignLintError(f"Failed to run git for --changed: {exc}") from exc

    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise DesignLintError(f"git status failed for --changed: {err or 'not a git repository'}")

    found: set[str] = set()
    for raw_line in proc.stdout.decode("utf-8", errors="replace").splitlines():
        if len(raw_line) < 4:
            continue
        status = raw_line[:2]
        if "D" in status:
            continue
        path_part = raw_line[3:].strip()
        if " -> " in path_part:
            path_part = path_part.split(" -> ", 1)[1].strip()
        if path_part.startswith('"') and path_part.endswith('"'):
            path_part = path_part[1:-1]
        rel = _normalize_posix(path_part)
        parts = rel.split("/")
        if any(part in IGNORED_DIRS for part in parts[:-1]):
            continue
        ext = posixpath.splitext(rel)[1].lower()
        if ext in SUPPORTED_EXTENSIONS and (project_root / rel).is_file():
            found.add(rel)
    return sorted(found)


def _make_finding(rel_path: str, line: int, rule: str, message: str, raw_lines: list[str]) -> dict[str, Any]:
    snippet = raw_lines[line - 1].strip() if 1 <= line <= len(raw_lines) else ""
    if len(snippet) > 160:
        snippet = snippet[:157] + "..."
    return {
        "path": rel_path,
        "line": line,
        "rule": rule,
        "message": message,
        "snippet": snippet,
    }


def lint_file(rel_path: str, text: str) -> list[dict[str, Any]]:
    """Run all 11 anti-AI-slop rules against a single source file."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    raw_lines = normalized.split("\n")
    cleaned = _strip_comments(normalized)
    clean_lines = cleaned.split("\n")
    ext = posixpath.splitext(rel_path)[1].lower()
    is_css = ext in (".css", ".scss")

    findings: list[dict[str, Any]] = []
    emitted_keys: set[tuple[str, int]] = set()

    def add(rule: str, line: int, message: str) -> None:
        key = (rule, line)
        if key not in emitted_keys:
            emitted_keys.add(key)
            findings.append(_make_finding(rel_path, line, rule, message, raw_lines))

    # 1. transition-all
    for m in _TRANSITION_ALL_CSS_RE.finditer(cleaned):
        add("transition-all", _line_number(cleaned, m.start()), "transition: all 대신 필요한 속성만 지정하세요.")
    for m in _TRANSITION_ALL_TW_RE.finditer(cleaned):
        add("transition-all", _line_number(cleaned, m.start()), "transition-all 대신 전환할 속성을 명시하세요.")

    # 2. gradient-text (windowed check)
    clip_positions = [_line_number(cleaned, m.start()) for m in _BG_CLIP_TEXT_RE.finditer(cleaned)]
    trans_positions = [_line_number(cleaned, m.start()) for m in _TEXT_TRANSPARENT_RE.finditer(cleaned)]
    for clip_line in clip_positions:
        if any(abs(clip_line - t_line) <= 8 for t_line in trans_positions):
            add("gradient-text", clip_line, "그라데이션 글자 대신 단색 타이포 위계를 사용하세요.")

    # 3. purple-gradient & 5. decorative-radial
    for m in _GRADIENT_FUNC_RE.finditer(cleaned):
        ln = _line_number(cleaned, m.start())
        if _is_purple_color(m.group(1)):
            add("purple-gradient", ln, "장식용 보라/바이올렛/인디고 그라데이션을 피하세요.")
    for m in _RADIAL_GRADIENT_RE.finditer(cleaned):
        add("decorative-radial", _line_number(cleaned, m.start()), "장식용 radial-gradient 배경 후광을 피하세요.")
    for idx, line in enumerate(clean_lines, start=1):
        if _TW_PURPLE_GRAD_RE.search(line) and _TW_PURPLE_STOP_RE.search(line):
            add("purple-gradient", idx, "Tailwind 보라/인디고 계열 장식 그라데이션을 피하세요.")

    # 4. neon-glow
    for m in _BOX_SHADOW_RE.finditer(cleaned):
        if _is_neon_shadow_value(m.group(1)):
            add("neon-glow", _line_number(cleaned, m.start()), "오프셋 없는 고블러 색 글로우 대신 얇은 테두리나 은은한 그림자를 쓰세요.")
    for m in _TW_SHADOW_ARBITRARY_RE.finditer(cleaned):
        val = m.group(1).replace("_", " ")
        if _is_neon_shadow_value(val):
            add("neon-glow", _line_number(cleaned, m.start()), "임의 Tailwind 색 글로우 그림자를 피하세요.")

    # 6. uppercase-eyebrow
    for idx, line in enumerate(clean_lines):
        if _HEADING_OPEN_RE.search(line):
            start_look = max(0, idx - 4)
            for back in range(start_look, idx):
                candidate = clean_lines[back]
                if _UPPERCASE_RE.search(candidate) and _WIDE_TRACKING_RE.search(candidate):
                    add("uppercase-eyebrow", back + 1, "제목 위 대문자·넓은 자간 eyebrow 라벨을 피하세요.")
                    break
    for m in _CSS_EYEBROW_RULE_RE.finditer(cleaned):
        body = m.group(2)
        if _UPPERCASE_RE.search(body) and _has_wide_tracking(body):
            add("uppercase-eyebrow", _line_number(cleaned, m.start()), "eyebrow 스타일에 대문자·넓은 자간을 피하세요.")

    # 7. emoji-as-icon
    for m in _EMOJI_CONTEXT_TAG_RE.finditer(cleaned):
        if _EMOJI_CHAR_RE.search(m.group(2)):
            add("emoji-as-icon", _line_number(cleaned, m.start()), "버튼·제목·링크의 아이콘 자리에 장식 이모지를 쓰지 마세요.")
    for m in _ICON_CLASS_TAG_RE.finditer(cleaned):
        if _EMOJI_CHAR_RE.search(m.group(2)):
            add("emoji-as-icon", _line_number(cleaned, m.start()), "icon/badge 요소에 장식 이모지를 쓰지 마세요.")

    # 8. outline-none-no-focus
    if is_css:
        has_file_focus_visible = bool(re.search(r""":focus-visible\b""", cleaned))
        for m in _CSS_RULE_BLOCK_RE.finditer(cleaned):
            selector = m.group(1)
            body = m.group(2)
            if _OUTLINE_NONE_RE.search(body):
                if not _FOCUS_REPLACEMENT_RE.search(body) and not (
                    ":focus" in selector and has_file_focus_visible
                ):
                    add(
                        "outline-none-no-focus",
                        _line_number(cleaned, m.start(2)),
                        "대체 포커스 표시 없이 outline: none/0으로 포커스를 제거하지 마세요.",
                    )
    else:
        for m in _TAG_ATTR_RE.finditer(cleaned):
            tag = m.group(0)
            if _OUTLINE_NONE_RE.search(tag) and not _FOCUS_REPLACEMENT_RE.search(tag):
                add(
                    "outline-none-no-focus",
                    _line_number(cleaned, m.start()),
                    "대체 포커스 표시(focus-visible/ring 등) 없이 outline-none을 쓰지 마세요.",
                )

    # 9. button-arrow
    for m in _BUTTON_ARROW_RE.finditer(cleaned):
        add("button-arrow", _line_number(cleaned, m.start()), "버튼·링크 끝의 장식용 화살표(→)를 제거하세요.")

    # 10. middledot-chain
    for idx, line in enumerate(clean_lines, start=1):
        if _MIDDLEDOT_CHAIN_RE.search(line):
            add("middledot-chain", idx, "한 줄에 가운뎃점(·)을 2개 이상 연결하지 마세요.")

    # 11. card-side-stripe
    if is_css:
        for m in _CSS_RULE_BLOCK_RE.finditer(cleaned):
            body = m.group(2)
            bl = _BORDER_LEFT_CSS_RE.search(body)
            if bl and _RADIUS_RE.search(body):
                width = float(bl.group(1))
                unit = (bl.group(2) or "px").lower()
                if (unit == "px" and width >= 3.0) or (unit == "rem" and width >= 0.1875):
                    add("card-side-stripe", _line_number(cleaned, m.start(2)), "둥근 카드 한쪽 면의 굵은 색 막대(border-left >= 3px)를 피하세요.")
    else:
        for m in _TAG_ATTR_RE.finditer(cleaned):
            tag = m.group(0)
            has_stripe = False
            tw = _BORDER_LEFT_TW_RE.search(tag)
            if tw:
                val = float(tw.group(1) or tw.group(2))
                if val >= 3.0:
                    has_stripe = True
            else:
                bl = _BORDER_LEFT_CSS_RE.search(tag)
                if bl:
                    width = float(bl.group(1))
                    unit = (bl.group(2) or "px").lower()
                    if (unit == "px" and width >= 3.0) or (unit == "rem" and width >= 0.1875):
                        has_stripe = True
            if has_stripe and _RADIUS_RE.search(tag):
                add("card-side-stripe", _line_number(cleaned, m.start()), "둥근 카드 한쪽 면의 굵은 색 막대(border-left >= 3px)를 피하세요.")

    findings.sort(key=lambda item: (item["line"], item["rule"]))
    return findings


def _load_baseline(baseline_path: Path) -> Counter[tuple[str, str, str]]:
    if not baseline_path.is_file():
        raise DesignLintError(f"Baseline file not found: {baseline_path}")
    try:
        raw = json.loads(baseline_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DesignLintError(f"Failed to parse baseline {baseline_path}: {exc}") from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("entries"), list):
        raise DesignLintError(f"Invalid baseline format in {baseline_path}")
    counts: Counter[tuple[str, str, str]] = Counter()
    for entry in raw["entries"]:
        if isinstance(entry, dict):
            p = entry.get("path", "")
            r = entry.get("rule", "")
            s = entry.get("snippet", "")
            if isinstance(p, str) and isinstance(r, str) and isinstance(s, str):
                counts[(p, r, s)] += 1
    return counts


def _write_baseline(baseline_path: Path, findings: list[dict[str, Any]]) -> None:
    entries = sorted(
        (
            {"path": f["path"], "rule": f["rule"], "snippet": f["snippet"]}
            for f in findings
        ),
        key=lambda e: (e["path"], e["rule"], e["snippet"]),
    )
    payload = {"schema_version": 1, "entries": entries}
    baseline_path.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    with baseline_path.open("wb") as handle:
        handle.write(rendered.encode("utf-8"))


def run_lint(
    project_root: Path,
    *,
    changed_only: bool = False,
    baseline_path: Path | None = None,
) -> tuple[list[str], list[dict[str, Any]]]:
    ignore_rules, ignore_paths = _load_policy_exceptions(project_root)
    files = _collect_changed_files(project_root) if changed_only else _collect_all_files(project_root)
    scanned: list[str] = []
    findings: list[dict[str, Any]] = []

    for rel in files:
        if _is_ignored_path(rel, ignore_paths):
            continue
        scanned.append(rel)
        text = (project_root / rel).read_text(encoding="utf-8-sig", errors="replace")
        for item in lint_file(rel, text):
            if item["rule"] not in ignore_rules:
                findings.append(item)

    if baseline_path is not None:
        baseline_counts = _load_baseline(baseline_path)
        remaining: list[dict[str, Any]] = []
        for item in findings:
            key = (item["path"], item["rule"], item["snippet"])
            if baseline_counts[key] > 0:
                baseline_counts[key] -= 1
            else:
                remaining.append(item)
        findings = remaining

    findings.sort(key=lambda item: (item["path"], item["line"], item["rule"]))
    return scanned, findings


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Static anti-AI-slop design linter (warning-only unless --strict)."
    )
    parser.add_argument(
        "--project",
        default=".",
        help="Target project root directory (default: current directory).",
    )
    parser.add_argument(
        "--changed",
        action="store_true",
        help="Scan only git-modified/added/untracked UI files.",
    )
    parser.add_argument(
        "--write-baseline",
        default=None,
        help="Save current findings as a baseline JSON file and exit 0.",
    )
    parser.add_argument(
        "--baseline",
        default=None,
        help="Report only new findings not present in the given baseline JSON file.",
    )
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit 1 when any findings are reported (default: warning-only, exit 0).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    project_root = Path(args.project).resolve()

    try:
        if args.write_baseline:
            scanned, findings = run_lint(project_root, changed_only=args.changed, baseline_path=None)
            out_path = Path(args.write_baseline)
            if not out_path.is_absolute():
                out_path = project_root / out_path
            _write_baseline(out_path, findings)
            msg = f"[design_lint] baseline written: {out_path} ({len(findings)} entries from {len(scanned)} files)\n"
            sys.stdout.buffer.write(msg.encode("utf-8"))
            sys.stdout.buffer.flush()
            return 0

        baseline_path: Path | None = None
        if args.baseline:
            baseline_path = Path(args.baseline)
            if not baseline_path.is_absolute():
                baseline_path = project_root / baseline_path

        scanned, findings = run_lint(
            project_root,
            changed_only=args.changed,
            baseline_path=baseline_path,
        )

        if args.as_json:
            by_rule: dict[str, int] = {}
            for item in findings:
                by_rule[item["rule"]] = by_rule.get(item["rule"], 0) + 1
            payload = {
                "schema_version": 1,
                "project": project_root.name,
                "strict": bool(args.strict),
                "scanned_files": len(scanned),
                "summary": {
                    "finding_count": len(findings),
                    "by_rule": dict(sorted(by_rule.items())),
                },
                "findings": findings,
            }
            out = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        else:
            lines = [
                f"{item['path']}:{item['line']} [{item['rule']}] {item['message']}"
                for item in findings
            ]
            lines.append(
                f"[design_lint] scanned={len(scanned)} findings={len(findings)} strict={int(bool(args.strict))}"
            )
            out = "\n".join(lines) + "\n"

        sys.stdout.buffer.write(out.encode("utf-8"))
        sys.stdout.buffer.flush()

        if args.strict and findings:
            return 1
        return 0
    except DesignLintError as exc:
        sys.stderr.write(f"[design_lint] ERROR: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
