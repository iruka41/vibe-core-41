"""Pure-stdlib lightweight code map, impact analysis, and visualization tool.

Scans `.py`, `.js`, `.jsx`, `.ts`, `.tsx`, and `.mjs` files in a project,
extracts line counts, exported/top-level symbols, and internal dependency edges,
detects oversized files and dependency cycles, and emits:
- `code-map.json`: machine-readable graph, summary, and warnings
- `CODE_MAP.md`: compact AI-readable summary with a Mermaid diagram
- `code-map.html`: self-contained interactive SVG visualizer (no external CDN)

Supports `--impact <relpath>` for 1st- and 2nd-degree reverse dependency lookup.
"""

from __future__ import annotations

import argparse
import ast
from collections import defaultdict, deque
import html
import json
import os
from pathlib import Path
import posixpath
import re
import sys
from typing import Any

SUPPORTED_EXTENSIONS = frozenset({".py", ".js", ".jsx", ".ts", ".tsx", ".mjs"})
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

JS_EXTENSIONS = (".ts", ".tsx", ".js", ".jsx", ".mjs")
JS_ESM_SWAP = {
    ".js": (".ts", ".tsx"),
    ".jsx": (".tsx",),
    ".mjs": (".mts", ".ts"),
}

# Preserve string literals while stripping /* ... */ and // ... comments.
_JS_STRIP_RE = re.compile(
    r"""(?P<string>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`)"""
    r"""|(?P<block>/\*[\s\S]*?\*/)"""
    r"""|(?P<line>//[^\n]*)""",
)
_JS_EXPORT_DECL_RE = re.compile(
    r"""\bexport\s+(?:default\s+)?(?:(?:async\s+)?function\*?\s+|(?:abstract\s+)?class\s+|(?:const|let|var)\s+|(?:type|interface|enum)\s+)([A-Za-z_$][A-Za-z0-9_$]*)"""
)
_JS_EXPORT_LIST_RE = re.compile(r"""\bexport\s+(?:type\s+)?\{([^}]*)\}""")
_JS_IMPORT_FROM_RE = re.compile(
    r"""\b(?:import|export)\s+(?:type\s+)?(?:[^'";]+?\s+from\s+)?["']([^"']+)["']"""
)
_JS_REQUIRE_RE = re.compile(r"""\brequire\s*\(\s*["']([^"']+)["']\s*\)""")
_JS_DYNAMIC_IMPORT_RE = re.compile(r"""\bimport\s*\(\s*["']([^"']+)["']\s*\)""")


class CodeMapError(Exception):
    """Domain error mapped to exit code 2."""


def _normalize_rel_path(raw: str, project_root: Path | None = None) -> str:
    cleaned = raw.strip()
    if project_root is not None:
        candidate = Path(cleaned)
        if candidate.is_absolute():
            try:
                rel = candidate.resolve().relative_to(project_root.resolve())
                return rel.as_posix()
            except ValueError:
                pass
    posix = cleaned.replace("\\", "/")
    normalized = posixpath.normpath(posix)
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized


def _folder_of(rel_path: str) -> str:
    parent = posixpath.dirname(rel_path)
    return parent if parent else "."


def _language_of(rel_path: str) -> str:
    ext = posixpath.splitext(rel_path)[1].lower()
    if ext == ".py":
        return "python"
    if ext in (".ts", ".tsx"):
        return "typescript"
    return "javascript"


def _dedupe_preserve(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def scan_project(project_root: Path) -> list[str]:
    """Return sorted POSIX relative paths of scannable source files."""
    if not project_root.is_dir():
        raise CodeMapError(f"Project directory not found: {project_root}")

    collected: list[str] = []
    for dirpath, dirnames, filenames in os.walk(project_root):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS)
        base = Path(dirpath)
        for filename in sorted(filenames):
            ext = os.path.splitext(filename)[1].lower()
            if ext in SUPPORTED_EXTENSIONS:
                full = base / filename
                rel = full.relative_to(project_root).as_posix()
                collected.append(rel)
    return sorted(collected)


def _read_source(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig", errors="replace")


def _build_python_module_index(py_files: list[str]) -> tuple[dict[str, str], dict[str, str]]:
    """Map dotted module names to POSIX relative file paths.

    Returns `(canonical_index, src_alias_index)`. Alias entries are only added
    when they do not collide with canonical names or other aliases.
    """
    canonical: dict[str, str] = {}
    alias_candidates: dict[str, set[str]] = defaultdict(set)

    for rel in py_files:
        without_ext = rel[:-3]
        parts = without_ext.split("/")
        if parts[-1] == "__init__":
            mod_parts = parts[:-1]
        else:
            mod_parts = parts

        if mod_parts:
            mod_name = ".".join(mod_parts)
            canonical[mod_name] = rel
            if mod_parts[0] == "src" and len(mod_parts) > 1:
                alias = ".".join(mod_parts[1:])
                alias_candidates[alias].add(rel)

    aliases: dict[str, str] = {}
    for mod_name, targets in alias_candidates.items():
        if mod_name not in canonical and len(targets) == 1:
            aliases[mod_name] = next(iter(targets))
    return canonical, aliases


def _lookup_python_module(
    mod_name: str,
    canonical: dict[str, str],
    aliases: dict[str, str],
) -> str | None:
    if not mod_name:
        return None
    if mod_name in canonical:
        return canonical[mod_name]
    return aliases.get(mod_name)


def _resolve_python_imports(
    rel_path: str,
    tree: ast.Module,
    canonical: dict[str, str],
    aliases: dict[str, str],
) -> list[str]:
    targets: set[str] = set()
    dir_rel = _folder_of(rel_path)
    dir_parts = [] if dir_rel == "." else dir_rel.split("/")

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found = _lookup_python_module(alias.name, canonical, aliases)
                if found is not None and found != rel_path:
                    targets.add(found)
        elif isinstance(node, ast.ImportFrom):
            base_module = node.module or ""
            if node.level > 0:
                up = node.level - 1
                if up > len(dir_parts):
                    continue
                prefix_parts = dir_parts[: len(dir_parts) - up]
                if base_module:
                    full_base = ".".join([*prefix_parts, *base_module.split(".")])
                else:
                    full_base = ".".join(prefix_parts)
            else:
                full_base = base_module

            matched_sub = False
            for alias in node.names:
                if alias.name == "*":
                    continue
                sub_name = f"{full_base}.{alias.name}" if full_base else alias.name
                found_sub = _lookup_python_module(sub_name, canonical, aliases)
                if found_sub is not None and found_sub != rel_path:
                    targets.add(found_sub)
                    matched_sub = True

            if full_base and not matched_sub:
                found_base = _lookup_python_module(full_base, canonical, aliases)
                if found_base is not None and found_base != rel_path:
                    targets.add(found_base)
            elif full_base:
                # Keep direct package/__init__.py edge only when importing symbols from it directly.
                has_symbol_import = any(
                    alias.name != "*"
                    and _lookup_python_module(
                        f"{full_base}.{alias.name}" if full_base else alias.name,
                        canonical,
                        aliases,
                    )
                    is None
                    for alias in node.names
                )
                if has_symbol_import:
                    found_base = _lookup_python_module(full_base, canonical, aliases)
                    if found_base is not None and found_base != rel_path:
                        targets.add(found_base)

    return sorted(targets)


def _parse_python(
    rel_path: str,
    text: str,
    canonical: dict[str, str],
    aliases: dict[str, str],
) -> tuple[int, list[str], list[str]]:
    line_count = len(text.splitlines())
    try:
        tree = ast.parse(text, filename=rel_path)
    except SyntaxError:
        return line_count, [], []

    symbols: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            symbols.append(node.name)

    imports = _resolve_python_imports(rel_path, tree, canonical, aliases)
    return line_count, _dedupe_preserve(symbols), imports


def _strip_js_comments(text: str) -> str:
    def _replace(match: re.Match[str]) -> str:
        if match.group("string") is not None:
            return match.group("string")
        if match.group("block") is not None:
            return "\n" * match.group("block").count("\n")
        return ""

    return _JS_STRIP_RE.sub(_replace, text)


def _resolve_js_ts_import(rel_path: str, spec: str, file_set: set[str]) -> str | None:
    if not (spec.startswith("./") or spec.startswith("../")):
        return None

    base_dir = _folder_of(rel_path)
    joined = spec if base_dir == "." else f"{base_dir}/{spec}"
    norm = posixpath.normpath(joined)
    if norm.startswith("../"):
        return None

    if norm in file_set:
        return norm

    root_no_ext, ext = posixpath.splitext(norm)
    ext_lower = ext.lower()
    if ext_lower in JS_ESM_SWAP:
        for replacement in JS_ESM_SWAP[ext_lower]:
            candidate = root_no_ext + replacement
            if candidate in file_set:
                return candidate

    for candidate_ext in JS_EXTENSIONS:
        candidate = norm + candidate_ext
        if candidate in file_set:
            return candidate

    for candidate_ext in JS_EXTENSIONS:
        candidate = f"{norm}/index{candidate_ext}"
        if candidate in file_set:
            return candidate

    return None


def _parse_js_ts(rel_path: str, text: str, file_set: set[str]) -> tuple[int, list[str], list[str]]:
    line_count = len(text.splitlines())
    cleaned = _strip_js_comments(text)

    symbols: list[str] = []
    for match in _JS_EXPORT_DECL_RE.finditer(cleaned):
        symbols.append(match.group(1))
    for match in _JS_EXPORT_LIST_RE.finditer(cleaned):
        body = match.group(1)
        for item in body.split(","):
            token = item.strip()
            if not token:
                continue
            token = re.sub(r"^type\s+", "", token)
            if re.search(r"\bas\s+", token):
                exported = re.split(r"\bas\s+", token, maxsplit=1)[1].strip()
            else:
                exported = token
            if re.match(r"^[A-Za-z_$][A-Za-z0-9_$]*$", exported):
                symbols.append(exported)

    specs: list[str] = []
    for pattern in (_JS_IMPORT_FROM_RE, _JS_REQUIRE_RE, _JS_DYNAMIC_IMPORT_RE):
        for match in pattern.finditer(cleaned):
            specs.append(match.group(1).strip())

    imports: set[str] = set()
    for spec in specs:
        target = _resolve_js_ts_import(rel_path, spec, file_set)
        if target is not None and target != rel_path:
            imports.add(target)

    return line_count, _dedupe_preserve(symbols), sorted(imports)


def _canonicalize_cycle(raw_cycle: list[str]) -> tuple[str, ...]:
    min_idx = min(range(len(raw_cycle)), key=lambda i: raw_cycle[i])
    rotated = raw_cycle[min_idx:] + raw_cycle[:min_idx]
    return tuple([*rotated, rotated[0]])


def detect_cycles(nodes: list[str], outgoing: dict[str, list[str]]) -> list[list[str]]:
    """Detect dependency cycles via 3-color DFS and return canonical sorted cycles."""
    color: dict[str, int] = {node: 0 for node in nodes}
    stack: list[str] = []
    stack_pos: dict[str, int] = {}
    found: set[tuple[str, ...]] = set()

    def dfs(node: str) -> None:
        color[node] = 1
        stack_pos[node] = len(stack)
        stack.append(node)

        for nxt in outgoing.get(node, ()):
            nxt_color = color.get(nxt, 0)
            if nxt_color == 1:
                start = stack_pos[nxt]
                cycle = _canonicalize_cycle(stack[start:])
                found.add(cycle)
            elif nxt_color == 0:
                dfs(nxt)

        stack.pop()
        stack_pos.pop(node, None)
        color[node] = 2

    for node in nodes:
        if color[node] == 0:
            dfs(node)

    return [list(cycle) for cycle in sorted(found)]


def compute_impact(incoming: dict[str, set[str]], target: str) -> dict[str, list[str]]:
    """Compute 1st-degree (direct) and 2nd-degree (indirect) reverse dependencies."""
    direct = sorted(incoming.get(target, set()) - {target})
    direct_set = set(direct)
    visited: set[str] = {target, *direct_set}
    queue: deque[str] = deque(direct)
    indirect: set[str] = set()

    while queue:
        current = queue.popleft()
        for caller in sorted(incoming.get(current, set())):
            if caller not in visited:
                visited.add(caller)
                indirect.add(caller)
                queue.append(caller)

    return {"direct": direct, "indirect": sorted(indirect)}


def build_code_map(project_root: Path, *, max_lines: int = 700) -> dict[str, Any]:
    """Analyze project_root and return deterministic code-map data."""
    if max_lines < 1:
        raise CodeMapError("--max-lines must be a positive integer.")

    files = scan_project(project_root)
    file_set = set(files)
    py_files = [rel for rel in files if rel.lower().endswith(".py")]
    py_canonical, py_aliases = _build_python_module_index(py_files)

    outgoing: dict[str, list[str]] = {}
    incoming: dict[str, set[str]] = {rel: set() for rel in files}
    raw_nodes: dict[str, dict[str, Any]] = {}

    for rel in files:
        text = _read_source(project_root / rel)
        if rel.lower().endswith(".py"):
            lines, symbols, imports = _parse_python(rel, text, py_canonical, py_aliases)
        else:
            lines, symbols, imports = _parse_js_ts(rel, text, file_set)

        outgoing[rel] = imports
        for target in imports:
            incoming[target].add(rel)

        raw_nodes[rel] = {
            "path": rel,
            "folder": _folder_of(rel),
            "language": _language_of(rel),
            "lines": lines,
            "oversized": lines > max_lines,
            "in_cycle": False,
            "symbols": symbols,
            "imports": imports,
            "imported_by": [],
        }

    cycles = detect_cycles(files, outgoing)
    cycle_nodes: set[str] = set()
    cycle_edges: set[tuple[str, str]] = set()
    for cycle in cycles:
        for idx in range(len(cycle) - 1):
            src, dst = cycle[idx], cycle[idx + 1]
            cycle_nodes.add(src)
            cycle_nodes.add(dst)
            cycle_edges.add((src, dst))

    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    total_lines = 0

    for rel in files:
        node = raw_nodes[rel]
        node["in_cycle"] = rel in cycle_nodes
        node["imported_by"] = sorted(incoming.get(rel, set()))
        total_lines += node["lines"]
        nodes.append(node)
        for dst in outgoing[rel]:
            edges.append(
                {
                    "source": rel,
                    "target": dst,
                    "in_cycle": (rel, dst) in cycle_edges,
                }
            )

    oversized_files = sorted(
        (
            {"path": n["path"], "lines": n["lines"]}
            for n in nodes
            if n["oversized"]
        ),
        key=lambda item: (-item["lines"], item["path"]),
    )

    return {
        "schema_version": 1,
        "project": project_root.name,
        "max_lines": max_lines,
        "summary": {
            "total_files": len(nodes),
            "total_lines": total_lines,
            "total_edges": len(edges),
            "oversized_count": len(oversized_files),
            "cycle_count": len(cycles),
        },
        "warnings": {
            "oversized_files": oversized_files,
            "cycles": cycles,
        },
        "nodes": nodes,
        "edges": edges,
    }


def _mermaid_label(text: str) -> str:
    return text.replace("\\", "/").replace('"', "'")


def render_markdown(data: dict[str, Any]) -> str:
    """Render compact AI-readable CODE_MAP.md with Mermaid dependency graph."""
    summary = data["summary"]
    warnings = data["warnings"]
    nodes: list[dict[str, Any]] = data["nodes"]
    edges: list[dict[str, Any]] = data["edges"]
    max_lines = data["max_lines"]

    lines: list[str] = [
        f"# CODE_MAP — {data['project']}",
        "",
        "## 전체 통계",
        "",
        f"- 스캔 파일: `{summary['total_files']}`",
        f"- 총 줄 수: `{summary['total_lines']}`",
        f"- 내부 의존 간선: `{summary['total_edges']}`",
        f"- 줄 수 초과 경고(`>{max_lines}`줄): `{summary['oversized_count']}`",
        f"- 순환 의존: `{summary['cycle_count']}`",
        "",
        "## 경고",
        "",
        f"### {max_lines}줄 초과 파일",
        "",
    ]

    if warnings["oversized_files"]:
        for item in warnings["oversized_files"]:
            lines.append(f"- `{item['path']}` ({item['lines']}줄)")
    else:
        lines.append("- 없음")

    lines.extend(["", "### 순환 의존", ""])
    if warnings["cycles"]:
        for cycle in warnings["cycles"]:
            lines.append("- " + " -> ".join(f"`{p}`" for p in cycle))
    else:
        lines.append("- 없음")

    lines.extend(["", "## 의존성 그래프 (Mermaid)", ""])
    if nodes:
        node_ids = {node["path"]: f"n{idx}" for idx, node in enumerate(nodes)}
        lines.append("```mermaid")
        lines.append("flowchart LR")
        for node in nodes:
            nid = node_ids[node["path"]]
            flags: list[str] = []
            if node["oversized"]:
                flags.append(f">{max_lines}")
            if node["in_cycle"]:
                flags.append("CYCLE")
            suffix = f" [{' '.join(flags)}]" if flags else ""
            label = _mermaid_label(f"{node['path']} ({node['lines']}L){suffix}")
            lines.append(f'    {nid}["{label}"]')
        for edge in edges:
            src_id = node_ids[edge["source"]]
            dst_id = node_ids[edge["target"]]
            arrow = "==>" if edge["in_cycle"] else "-->"
            lines.append(f"    {src_id} {arrow} {dst_id}")
        for node in nodes:
            if node["oversized"]:
                lines.append(f"    style {node_ids[node['path']]} stroke:#dc2626,stroke-width:2px")
            elif node["in_cycle"]:
                lines.append(f"    style {node_ids[node['path']]} stroke:#d97706,stroke-width:2px")
        lines.append("```")
    else:
        lines.append("스캔된 소스 파일이 없습니다.")

    lines.extend(["", "## 폴더별 구조", ""])
    by_folder: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for node in nodes:
        by_folder[node["folder"]].append(node)

    if by_folder:
        for folder in sorted(by_folder.keys()):
            lines.append(f"### `{folder}/`")
            lines.append("")
            for node in by_folder[folder]:
                badges: list[str] = []
                if node["oversized"]:
                    badges.append(f"⚠️ >{max_lines}줄")
                if node["in_cycle"]:
                    badges.append("🔁 순환")
                badge_str = f" ({', '.join(badges)})" if badges else ""
                syms = ", ".join(f"`{s}`" for s in node["symbols"][:12])
                if len(node["symbols"]) > 12:
                    syms += f" 외 {len(node['symbols']) - 12}개"
                if not syms:
                    syms = "없음"
                imps = ", ".join(f"`{p}`" for p in node["imports"]) or "없음"
                callers = ", ".join(f"`{p}`" for p in node["imported_by"]) or "없음"
                lines.append(f"- **`{node['path']}`** — `{node['lines']}줄`{badge_str}")
                lines.append(f"  - 심볼: {syms}")
                lines.append(f"  - 참조(imports): {imps}")
                lines.append(f"  - 피참조(imported_by): {callers}")
            lines.append("")
    else:
        lines.append("없음")
        lines.append("")

    return "\n".join(lines).rstrip("\n") + "\n"


def render_html(data: dict[str, Any]) -> str:
    """Render single self-contained interactive code-map.html without external CDNs."""
    safe_title = html.escape(f"CODE_MAP — {data['project']}")
    embedded_json = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")

    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{safe_title}</title>
<style>
  :root {{
    --bg: #F7F8FA;
    --surface: #FFFFFF;
    --surface-muted: #F1F3F6;
    --border: #E2E5EA;
    --border-strong: #CBD1DA;
    --text: #16181D;
    --muted: #5C6470;
    --subtle: #8A93A2;
    --select: #1D4ED8;
    --select-bg: #EFF6FF;
    --impact1: #B45309;
    --impact1-bg: #FFFBEB;
    --impact2: #6D28D9;
    --impact2-bg: #F5F3FF;
    --danger: #B91C1C;
    --danger-bg: #FEF2F2;
    --cycle: #9A3412;
    --cycle-bg: #FFF7ED;
    --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Noto Sans KR", sans-serif;
  }}
  * {{ box-sizing: border-box; }}
  html, body {{ height: 100%; }}
  body {{
    margin: 0;
    font-family: var(--sans);
    background: var(--bg);
    color: var(--text);
    display: flex;
    flex-direction: column;
    overflow: hidden;
    font-size: 13px;
    line-height: 1.45;
  }}
  header {{
    display: flex;
    align-items: center;
    gap: 14px;
    padding: 10px 16px;
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    flex-wrap: wrap;
    flex-shrink: 0;
  }}
  .brand {{
    display: flex;
    align-items: baseline;
    gap: 10px;
    min-width: 0;
  }}
  header h1 {{
    margin: 0;
    font-size: 14px;
    font-weight: 700;
    letter-spacing: -0.01em;
    white-space: nowrap;
  }}
  .stats {{
    display: flex;
    align-items: center;
    gap: 10px;
    font-size: 12px;
    color: var(--muted);
    white-space: nowrap;
  }}
  .stats strong {{ color: var(--text); font-weight: 600; }}
  .stats .stat-danger strong {{ color: var(--danger); }}
  .stats .stat-cycle strong {{ color: var(--cycle); }}
  .mode-group {{
    display: inline-flex;
    border: 1px solid var(--border);
    border-radius: 6px;
    overflow: hidden;
    background: var(--surface-muted);
  }}
  button.mode-btn {{
    appearance: none;
    border: 0;
    border-right: 1px solid var(--border);
    background: transparent;
    color: var(--muted);
    font-family: var(--sans);
    font-size: 12px;
    font-weight: 500;
    padding: 5px 12px;
    cursor: pointer;
    white-space: nowrap;
  }}
  button.mode-btn:last-child {{ border-right: 0; }}
  button.mode-btn:hover {{ color: var(--text); background: #E9ECEF; }}
  button.mode-btn.active {{
    background: var(--surface);
    color: var(--text);
    font-weight: 600;
    box-shadow: inset 0 -2px 0 var(--select);
  }}
  .controls {{
    margin-left: auto;
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
  }}
  input[type="search"] {{
    background: var(--surface);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 5px 10px;
    font-size: 12px;
    font-family: var(--sans);
    width: 200px;
  }}
  input[type="search"]:focus {{
    outline: none;
    border-color: var(--select);
  }}
  label.toggle {{
    display: inline-flex;
    align-items: center;
    gap: 5px;
    font-size: 12px;
    color: var(--muted);
    cursor: pointer;
    user-select: none;
    white-space: nowrap;
  }}
  label.toggle input {{
    margin: 0;
    accent-color: var(--select);
  }}
  label.toggle.hidden {{ display: none; }}
  button.ghost-btn {{
    appearance: none;
    background: var(--surface);
    color: var(--muted);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 5px 10px;
    font-family: var(--sans);
    font-size: 12px;
    cursor: pointer;
    white-space: nowrap;
  }}
  button.ghost-btn:hover {{ color: var(--text); border-color: var(--border-strong); }}
  main {{
    flex: 1;
    display: flex;
    min-height: 0;
  }}
  #hotspots {{
    width: 260px;
    flex-shrink: 0;
    background: var(--surface);
    border-right: 1px solid var(--border);
    overflow-y: auto;
    padding: 12px 12px 20px;
  }}
  .hs-section {{
    margin-bottom: 16px;
  }}
  .hs-section:last-child {{ margin-bottom: 0; }}
  .hs-title {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 11px;
    font-weight: 700;
    color: var(--muted);
    text-transform: none;
    letter-spacing: 0.01em;
    padding: 0 4px 6px;
    border-bottom: 1px solid var(--border);
    margin-bottom: 6px;
  }}
  .hs-count {{
    font-family: var(--mono);
    font-size: 11px;
    color: var(--subtle);
    font-weight: 500;
  }}
  .hs-list {{
    display: flex;
    flex-direction: column;
    gap: 2px;
  }}
  button.hs-item {{
    appearance: none;
    width: 100%;
    text-align: left;
    border: 1px solid transparent;
    border-radius: 5px;
    background: transparent;
    color: var(--text);
    padding: 5px 6px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    cursor: pointer;
    font-family: var(--mono);
    font-size: 11.5px;
  }}
  button.hs-item:hover {{ background: var(--surface-muted); }}
  button.hs-item.active {{
    background: var(--select-bg);
    border-color: #BFDBFE;
    color: var(--select);
    font-weight: 600;
  }}
  .hs-name {{
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    min-width: 0;
  }}
  .hs-badge {{
    flex-shrink: 0;
    font-family: var(--mono);
    font-size: 10.5px;
    padding: 1px 5px;
    border-radius: 4px;
    border: 1px solid var(--border);
    color: var(--muted);
    background: var(--surface-muted);
  }}
  .hs-badge.danger {{
    color: var(--danger);
    border-color: #FECACA;
    background: var(--danger-bg);
  }}
  .hs-badge.cycle {{
    color: var(--cycle);
    border-color: #FED7AA;
    background: var(--cycle-bg);
  }}
  .hs-badge.hub {{
    color: var(--select);
    border-color: #BFDBFE;
    background: var(--select-bg);
  }}
  .hs-empty {{
    font-size: 11.5px;
    color: var(--subtle);
    padding: 4px;
  }}
  #canvas-wrap {{
    flex: 1;
    min-width: 0;
    position: relative;
    overflow: hidden;
    background: var(--bg);
    cursor: grab;
  }}
  #canvas-wrap.dragging {{ cursor: grabbing; }}
  #breadcrumb {{
    position: absolute;
    top: 12px;
    left: 12px;
    z-index: 5;
    display: none;
    align-items: center;
    gap: 8px;
    padding: 5px 10px;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 6px;
    font-size: 12px;
    color: var(--muted);
  }}
  #breadcrumb.visible {{ display: inline-flex; }}
  #breadcrumb .bc-area {{
    font-family: var(--mono);
    font-weight: 600;
    color: var(--text);
  }}
  #breadcrumb button {{
    appearance: none;
    border: 0;
    background: transparent;
    color: var(--select);
    font-family: var(--sans);
    font-size: 12px;
    font-weight: 500;
    padding: 0;
    cursor: pointer;
  }}
  #breadcrumb button:hover {{ text-decoration: underline; }}
  #empty-state {{
    position: absolute;
    inset: 0;
    display: none;
    align-items: center;
    justify-content: center;
    pointer-events: none;
    z-index: 4;
  }}
  #empty-state.visible {{ display: flex; }}
  .empty-card {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 20px 28px;
    text-align: center;
    color: var(--text);
  }}
  .empty-card .empty-title {{ font-size: 14px; font-weight: 600; margin-bottom: 4px; }}
  .empty-card .empty-sub {{ font-size: 12px; color: var(--muted); }}
  svg {{
    width: 100%;
    height: 100%;
    display: block;
    user-select: none;
  }}
  .legend {{
    position: absolute;
    left: 12px;
    bottom: 12px;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 6px 10px;
    font-size: 11px;
    color: var(--muted);
    display: flex;
    gap: 12px;
    flex-wrap: wrap;
    pointer-events: none;
    z-index: 4;
  }}
  .legend-dot {{
    display: inline-block;
    width: 8px;
    height: 8px;
    border-radius: 2px;
    margin-right: 4px;
    vertical-align: middle;
  }}
  #inspector {{
    width: 320px;
    flex-shrink: 0;
    background: var(--surface);
    border-left: 1px solid var(--border);
    padding: 16px;
    overflow-y: auto;
  }}
  #inspector h2 {{
    margin: 0 0 8px 0;
    font-family: var(--mono);
    font-size: 13px;
    font-weight: 600;
    word-break: break-all;
    color: var(--text);
  }}
  .meta-row {{
    display: flex;
    gap: 6px;
    flex-wrap: wrap;
    margin-bottom: 12px;
  }}
  .tag {{
    display: inline-block;
    padding: 2px 6px;
    border-radius: 4px;
    font-size: 11px;
    font-family: var(--mono);
    background: var(--surface-muted);
    border: 1px solid var(--border);
    color: var(--muted);
  }}
  .tag.danger {{
    background: var(--danger-bg);
    border-color: #FECACA;
    color: var(--danger);
  }}
  .tag.cycle {{
    background: var(--cycle-bg);
    border-color: #FED7AA;
    color: var(--cycle);
  }}
  .tag.impact1 {{
    background: var(--impact1-bg);
    border-color: #FDE68A;
    color: var(--impact1);
  }}
  .tag.impact2 {{
    background: var(--impact2-bg);
    border-color: #DDD6FE;
    color: var(--impact2);
  }}
  .section {{
    margin-top: 14px;
    padding-top: 12px;
    border-top: 1px solid var(--border);
  }}
  .section h3 {{
    margin: 0 0 6px 0;
    font-size: 11.5px;
    font-weight: 700;
    color: var(--muted);
    display: flex;
    align-items: center;
    justify-content: space-between;
  }}
  .section h3 .dot {{
    display: inline-block;
    width: 7px;
    height: 7px;
    border-radius: 2px;
    margin-right: 5px;
    vertical-align: middle;
  }}
  ul.link-list {{
    margin: 0;
    padding: 0;
    list-style: none;
    display: flex;
    flex-direction: column;
    gap: 3px;
  }}
  ul.link-list li {{
    word-break: break-all;
  }}
  button.node-link {{
    appearance: none;
    width: 100%;
    text-align: left;
    border: 1px solid transparent;
    border-radius: 4px;
    background: transparent;
    color: var(--text);
    font-family: var(--mono);
    font-size: 11.5px;
    padding: 3px 6px;
    cursor: pointer;
    word-break: break-all;
  }}
  button.node-link:hover {{
    background: var(--surface-muted);
    border-color: var(--border);
    color: var(--select);
  }}
  .sym-list {{
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
  }}
  .sym {{
    font-family: var(--mono);
    font-size: 11px;
    background: var(--surface-muted);
    border: 1px solid var(--border);
    border-radius: 4px;
    padding: 1px 6px;
    color: var(--text);
  }}
  .empty-hint {{ color: var(--subtle); font-size: 12px; }}
  .clickable {{ cursor: pointer; }}
  .dimmed {{ opacity: 0.22; }}
  .edge-dim {{ opacity: 0.08; }}
  @media (max-width: 1040px) {{
    #hotspots {{ width: 210px; }}
    #inspector {{ width: 260px; }}
  }}
</style>
</head>
<body>
<header>
  <div class="brand">
    <h1 id="title">CODE_MAP</h1>
    <div class="stats" id="stats"></div>
  </div>
  <div class="mode-group" role="tablist" aria-label="보기 모드">
    <button class="mode-btn" data-mode="areas">영역 요약</button>
    <button class="mode-btn" data-mode="issues">문제만 보기</button>
    <button class="mode-btn" data-mode="files">파일 전체</button>
  </div>
  <div class="controls">
    <input id="search" type="search" placeholder="경로 또는 심볼 검색..." />
    <label class="toggle hidden" id="wrap-neighbors">
      <input type="checkbox" id="toggle-neighbors" />
      직접 연결된 이웃 파일 함께 보기
    </label>
    <label class="toggle" id="wrap-all-edges">
      <input type="checkbox" id="toggle-all-edges" />
      전체 선 표시
    </label>
    <button class="ghost-btn" id="reset-view">뷰 초기화</button>
  </div>
</header>
<main>
  <aside id="hotspots" aria-label="위험·핵심 파일"></aside>
  <div id="canvas-wrap">
    <div id="breadcrumb">
      <button type="button" id="bc-back">← 영역 요약</button>
      <span>/</span>
      <span class="bc-area" id="bc-area"></span>
      <span>·</span>
      <button type="button" id="bc-all">전체 파일 보기</button>
    </div>
    <div id="empty-state">
      <div class="empty-card">
        <div class="empty-title" id="empty-title">경고 파일 없음</div>
        <div class="empty-sub" id="empty-sub"></div>
      </div>
    </div>
    <svg id="graph" xmlns="http://www.w3.org/2000/svg">
      <defs>
        <marker id="arrow-muted" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="#94A3B8"></path>
        </marker>
        <marker id="arrow-out" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="#1D4ED8"></path>
        </marker>
        <marker id="arrow-impact1" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="#B45309"></path>
        </marker>
        <marker id="arrow-impact2" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="#6D28D9"></path>
        </marker>
        <marker id="arrow-cycle" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="#9A3412"></path>
        </marker>
      </defs>
      <g id="viewport">
        <g id="groups"></g>
        <g id="edges"></g>
        <g id="nodes"></g>
      </g>
    </svg>
    <div class="legend" id="legend"></div>
  </div>
  <aside id="inspector" aria-label="파일 상세">
    <div class="empty-hint">영역 카드 또는 파일 노드를 클릭하면 줄 수, 심볼, 참조 및 1차·2차 영향 범위를 표시합니다.</div>
  </aside>
</main>
<script id="code-map-data" type="application/json">{embedded_json}</script>
<script>
(() => {{
  const data = JSON.parse(document.getElementById("code-map-data").textContent);
  const SVG_NS = "http://www.w3.org/2000/svg";
  const MONO = 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
  const SANS = '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Noto Sans KR", sans-serif';

  const C = {{
    surface: "#FFFFFF",
    border: "#E2E5EA",
    borderStrong: "#CBD1DA",
    text: "#16181D",
    muted: "#5C6470",
    subtle: "#8A93A2",
    select: "#1D4ED8",
    selectBg: "#EFF6FF",
    impact1: "#B45309",
    impact1Bg: "#FFFBEB",
    impact2: "#6D28D9",
    impact2Bg: "#F5F3FF",
    danger: "#B91C1C",
    dangerBg: "#FEF2F2",
    cycle: "#9A3412",
    cycleBg: "#FFF7ED",
    edgeMuted: "#94A3B8"
  }};

  const AREA_CARD_W = 244;
  const AREA_CARD_H = 104;
  const FILE_W = 228;
  const FILE_H = 54;

  const nodeMap = new Map();
  for (const n of data.nodes) {{
    nodeMap.set(n.path, n);
  }}

  function escapeHtml(text) {{
    return String(text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }}

  function el(tag, attrs = {{}}) {{
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
    return node;
  }}

  function computeAreas(nodes) {{
    const nonRoot = nodes.filter(n => n.folder !== ".");
    const topSet = new Set(nonRoot.map(n => n.path.split("/")[0]));
    let useDepth2 = false;
    if (topSet.size === 1) {{
      const depth2Set = new Set();
      for (const n of nonRoot) {{
        const parts = n.path.split("/");
        if (parts.length >= 3) depth2Set.add(parts[0] + "/" + parts[1]);
      }}
      if (depth2Set.size >= 2) useDepth2 = true;
    }}
    const nodeArea = new Map();
    const areaInfo = new Map();
    for (const n of nodes) {{
      const parts = n.path.split("/");
      let area = "(root)";
      if (parts.length >= 2) {{
        area = (useDepth2 && parts.length >= 3) ? (parts[0] + "/" + parts[1]) : parts[0];
      }}
      nodeArea.set(n.path, area);
      if (!areaInfo.has(area)) {{
        areaInfo.set(area, {{ name: area, files: [], totalLines: 0, oversized: 0, cycle: 0 }});
      }}
      const info = areaInfo.get(area);
      info.files.push(n);
      info.totalLines += n.lines;
      if (n.oversized) info.oversized += 1;
      if (n.in_cycle) info.cycle += 1;
    }}
    const areaNames = [...areaInfo.keys()].sort((a, b) => a.localeCompare(b));
    const areaEdgesMap = new Map();
    for (const e of data.edges) {{
      const sa = nodeArea.get(e.source);
      const ta = nodeArea.get(e.target);
      if (!sa || !ta || sa === ta) continue;
      const key = sa + "->" + ta;
      if (!areaEdgesMap.has(key)) {{
        areaEdgesMap.set(key, {{ source: sa, target: ta, count: 0, hasCycle: false }});
      }}
      const entry = areaEdgesMap.get(key);
      entry.count += 1;
      if (e.in_cycle) entry.hasCycle = true;
    }}
    return {{ nodeArea, areaInfo, areaNames, areaEdges: [...areaEdgesMap.values()] }};
  }}

  const areaData = computeAreas(data.nodes);

  function computeImpact(targetPath) {{
    const target = nodeMap.get(targetPath);
    if (!target) return {{ outgoing: new Set(), impact1: new Set(), impact2: new Set() }};
    const outgoing = new Set(target.imports.filter(p => p !== targetPath && nodeMap.has(p)));
    const impact1 = new Set(target.imported_by.filter(p => p !== targetPath && nodeMap.has(p)));
    const visited = new Set([targetPath, ...impact1]);
    const queue = [...impact1];
    const impact2 = new Set();
    while (queue.length > 0) {{
      const cur = queue.shift();
      const cn = nodeMap.get(cur);
      if (!cn) continue;
      for (const caller of cn.imported_by) {{
        if (!visited.has(caller) && nodeMap.has(caller)) {{
          visited.add(caller);
          impact2.add(caller);
          queue.push(caller);
        }}
      }}
    }}
    return {{ outgoing, impact1, impact2 }};
  }}

  function truncate(text, maxLen) {{
    if (text.length <= maxLen) return text;
    return text.slice(0, maxLen - 1) + "…";
  }}

  document.getElementById("title").textContent = "CODE_MAP — " + data.project;
  const s = data.summary;
  document.getElementById("stats").innerHTML =
    `<span>영역 <strong>${{areaData.areaNames.length}}</strong></span>` +
    `<span>파일 <strong>${{s.total_files}}</strong></span>` +
    `<span>줄 <strong>${{s.total_lines.toLocaleString()}}</strong></span>` +
    `<span class="${{s.oversized_count ? "stat-danger" : ""}}">>${{data.max_lines}} <strong>${{s.oversized_count}}</strong></span>` +
    `<span class="${{s.cycle_count ? "stat-cycle" : ""}}">순환 <strong>${{s.cycle_count}}</strong></span>`;

  let viewMode = data.nodes.length > 20 ? "areas" : "files";
  let activeArea = null;
  let selectedPath = null;
  let showNeighbors = false;
  let showAllEdges = false;
  let searchQuery = "";
  let viewX = 0, viewY = 0, scale = 1;

  const customPositions = new Map();
  let lastLayoutPositions = new Map();
  let lastLayoutSize = {{ w: FILE_W, h: FILE_H }};

  const hotspotsEl = document.getElementById("hotspots");
  const svg = document.getElementById("graph");
  const viewport = document.getElementById("viewport");
  const groupsLayer = document.getElementById("groups");
  const edgesLayer = document.getElementById("edges");
  const nodesLayer = document.getElementById("nodes");
  const inspector = document.getElementById("inspector");
  const canvasWrap = document.getElementById("canvas-wrap");
  const breadcrumb = document.getElementById("breadcrumb");
  const bcArea = document.getElementById("bc-area");
  const emptyState = document.getElementById("empty-state");
  const emptyTitle = document.getElementById("empty-title");
  const emptySub = document.getElementById("empty-sub");
  const legendEl = document.getElementById("legend");
  const wrapNeighbors = document.getElementById("wrap-neighbors");
  const wrapAllEdges = document.getElementById("wrap-all-edges");
  const toggleNeighbors = document.getElementById("toggle-neighbors");
  const toggleAllEdges = document.getElementById("toggle-all-edges");
  const searchInput = document.getElementById("search");

  function applyTransform() {{
    viewport.setAttribute("transform", `translate(${{viewX}},${{viewY}}) scale(${{scale}})`);
  }}

  function fitViewport(boundsW, boundsH) {{
    const rect = canvasWrap.getBoundingClientRect();
    if (!rect.width || !rect.height || !boundsW || !boundsH) {{
      viewX = 24; viewY = 24; scale = 1;
      applyTransform();
      return;
    }}
    const padX = 48;
    const padY = 64;
    const sx = (rect.width - padX * 2) / boundsW;
    const sy = (rect.height - padY * 2) / boundsH;
    scale = Math.max(0.3, Math.min(1.05, Math.min(sx, sy)));
    viewX = (rect.width - boundsW * scale) / 2;
    viewY = Math.max(36, (rect.height - boundsH * scale) / 2);
    applyTransform();
  }}

  function centerOn(path) {{
    const pos = lastLayoutPositions.get(path);
    if (!pos) return;
    const rect = canvasWrap.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const cx = pos.x + lastLayoutSize.w / 2;
    const cy = pos.y + lastLayoutSize.h / 2;
    if (scale < 0.65) scale = 0.85;
    viewX = rect.width / 2 - cx * scale;
    viewY = rect.height / 2 - cy * scale;
    applyTransform();
  }}

  function renderHotspots() {{
    const oversized = data.nodes
      .filter(n => n.oversized)
      .sort((a, b) => b.lines - a.lines || a.path.localeCompare(b.path));
    const cycles = data.nodes
      .filter(n => n.in_cycle)
      .sort((a, b) => a.path.localeCompare(b.path));
    const hubs = data.nodes
      .filter(n => n.imported_by.length > 0)
      .sort((a, b) => b.imported_by.length - a.imported_by.length || a.path.localeCompare(b.path))
      .slice(0, 10);

    function sectionHtml(title, count, items, emptyText, badgeFn) {{
      const body = items.length
        ? items.map(n => {{
            const fileName = n.path.split("/").pop();
            const isAct = n.path === selectedPath ? " active" : "";
            return `<button type="button" class="hs-item${{isAct}}" data-hs="${{escapeHtml(n.path)}}" title="${{escapeHtml(n.path)}}">` +
              `<span class="hs-name">${{escapeHtml(fileName)}}</span>${{badgeFn(n)}}</button>`;
          }}).join("")
        : `<div class="hs-empty">${{emptyText}}</div>`;
      return `<div class="hs-section"><div class="hs-title"><span>${{title}}</span><span class="hs-count">${{count}}</span></div><div class="hs-list">${{body}}</div></div>`;
    }}

    hotspotsEl.innerHTML =
      sectionHtml(
        `>${{data.max_lines}}줄 초과`,
        oversized.length,
        oversized,
        "없음",
        n => `<span class="hs-badge danger">${{n.lines}}L</span>`
      ) +
      sectionHtml(
        "순환 의존",
        cycles.length,
        cycles,
        "없음",
        () => `<span class="hs-badge cycle">순환</span>`
      ) +
      sectionHtml(
        "핵심 허브",
        hubs.length,
        hubs,
        "피호출 파일 없음",
        n => `<span class="hs-badge hub">${{n.imported_by.length}}곳</span>`
      );

    hotspotsEl.querySelectorAll("button[data-hs]").forEach(btn => {{
      btn.addEventListener("click", () => focusFile(btn.getAttribute("data-hs")));
    }});
  }}

  function renderControls() {{
    document.querySelectorAll("button[data-mode]").forEach(btn => {{
      btn.classList.toggle("active", btn.getAttribute("data-mode") === viewMode);
    }});
    wrapNeighbors.classList.toggle("hidden", viewMode !== "issues");
    wrapAllEdges.classList.toggle("hidden", viewMode === "areas");

    if (viewMode === "files" && activeArea) {{
      breadcrumb.classList.add("visible");
      bcArea.textContent = activeArea;
    }} else {{
      breadcrumb.classList.remove("visible");
    }}

    if (viewMode === "areas") {{
      legendEl.innerHTML =
        `<span><span class="legend-dot" style="background:${{C.borderStrong}}"></span>영역 카드 클릭 시 파일 상세</span>` +
        `<span><span class="legend-dot" style="background:${{C.danger}}"></span>>${{data.max_lines}}줄 초과</span>` +
        `<span><span class="legend-dot" style="background:${{C.cycle}}"></span>순환 의존</span>`;
    }} else {{
      legendEl.innerHTML =
        `<span><span class="legend-dot" style="background:${{C.select}}"></span>선택 / 참조</span>` +
        `<span><span class="legend-dot" style="background:${{C.impact1}}"></span>1차 영향(직접)</span>` +
        `<span><span class="legend-dot" style="background:${{C.impact2}}"></span>2차 영향(간접)</span>` +
        `<span><span class="legend-dot" style="background:${{C.danger}}"></span>>${{data.max_lines}}줄</span>` +
        `<span><span class="legend-dot" style="background:${{C.cycle}}"></span>순환</span>`;
    }}
  }}

  function renderInspector() {{
    if (!selectedPath || !nodeMap.has(selectedPath)) {{
      inspector.innerHTML =
        `<div class="empty-hint">영역 카드 또는 파일 노드를 클릭하면 줄 수, 심볼, 참조 및 1차·2차 영향 범위를 표시합니다.</div>`;
      return;
    }}
    const n = nodeMap.get(selectedPath);
    const imp = computeImpact(selectedPath);
    const area = areaData.nodeArea.get(selectedPath) || n.folder;

    const tags = [
      `<span class="tag">${{escapeHtml(area)}}</span>`,
      `<span class="tag">${{escapeHtml(n.language)}}</span>`,
      `<span class="tag">${{n.lines}}줄</span>`
    ];
    if (n.oversized) tags.push(`<span class="tag danger">>${{data.max_lines}}줄 초과</span>`);
    if (n.in_cycle) tags.push(`<span class="tag cycle">순환 의존</span>`);

    function linkList(items, emptyText) {{
      if (!items.length) return `<ul class="link-list"><li class="empty-hint">${{emptyText}}</li></ul>`;
      return `<ul class="link-list">` +
        items.map(p => `<li><button type="button" class="node-link" data-jump="${{escapeHtml(p)}}">${{escapeHtml(p)}}</button></li>`).join("") +
        `</ul>`;
    }}

    const symsHtml = n.symbols.length
      ? n.symbols.map(sym => `<span class="sym">${{escapeHtml(sym)}}</span>`).join("")
      : `<span class="empty-hint">추출된 심볼 없음</span>`;

    const outList = [...imp.outgoing].sort();
    const imp1List = [...imp.impact1].sort();
    const imp2List = [...imp.impact2].sort();

    inspector.innerHTML =
      `<h2>${{escapeHtml(n.path)}}</h2>` +
      `<div class="meta-row">${{tags.join("")}}</div>` +
      `<div class="section"><h3><span><span class="dot" style="background:${{C.select}}"></span>참조하는 파일</span><span>${{outList.length}}</span></h3>${{linkList(outList, "없음")}}</div>` +
      `<div class="section"><h3><span><span class="dot" style="background:${{C.impact1}}"></span>1차 영향(직접)</span><span>${{imp1List.length}}</span></h3>${{linkList(imp1List, "없음")}}</div>` +
      `<div class="section"><h3><span><span class="dot" style="background:${{C.impact2}}"></span>2차 영향(간접)</span><span>${{imp2List.length}}</span></h3>${{linkList(imp2List, "없음")}}</div>` +
      `<div class="section"><h3><span>심볼</span><span>${{n.symbols.length}}</span></h3><div class="sym-list">${{symsHtml}}</div></div>`;

    inspector.querySelectorAll("button[data-jump]").forEach(btn => {{
      btn.addEventListener("click", () => focusFile(btn.getAttribute("data-jump")));
    }});
  }}

  function setEmpty(visible, title = "", sub = "") {{
    emptyState.classList.toggle("visible", visible);
    if (visible) {{
      emptyTitle.textContent = title;
      emptySub.textContent = sub;
    }}
  }}

  function renderAreaSummary(autoFit) {{
    groupsLayer.innerHTML = "";
    edgesLayer.innerHTML = "";
    nodesLayer.innerHTML = "";

    const q = searchQuery.toLowerCase();
    const areas = areaData.areaNames.filter(name => {{
      if (!q) return true;
      if (name.toLowerCase().includes(q)) return true;
      return areaData.areaInfo.get(name).files.some(
        n => n.path.toLowerCase().includes(q) || n.symbols.some(sym => sym.toLowerCase().includes(q))
      );
    }});

    if (!areas.length) {{
      setEmpty(true, "일치하는 영역 없음", "검색어를 지우거나 다른 키워드로 확인하세요.");
      return;
    }}
    setEmpty(false);

    const cols = Math.max(1, Math.min(3, Math.ceil(Math.sqrt(areas.length))));
    const gapX = 96;
    const gapY = 64;
    const pad = 40;
    const posMap = new Map();

    areas.forEach((name, idx) => {{
      const col = idx % cols;
      const row = Math.floor(idx / cols);
      posMap.set(name, {{
        x: pad + col * (AREA_CARD_W + gapX),
        y: pad + row * (AREA_CARD_H + gapY)
      }});
    }});

    const totalRows = Math.ceil(areas.length / cols);
    const boundsW = pad * 2 + cols * AREA_CARD_W + (cols - 1) * gapX;
    const boundsH = pad * 2 + totalRows * AREA_CARD_H + (totalRows - 1) * gapY;
    lastLayoutPositions = posMap;
    lastLayoutSize = {{ w: AREA_CARD_W, h: AREA_CARD_H }};

    const visibleAreaSet = new Set(areas);
    const edgeLookup = new Set(areaData.areaEdges.map(e => e.source + "->" + e.target));

    for (const e of areaData.areaEdges) {{
      if (!visibleAreaSet.has(e.source) || !visibleAreaSet.has(e.target)) continue;
      const p1 = posMap.get(e.source);
      const p2 = posMap.get(e.target);
      const c1x = p1.x + AREA_CARD_W / 2;
      const c1y = p1.y + AREA_CARD_H / 2;
      const c2x = p2.x + AREA_CARD_W / 2;
      const c2y = p2.y + AREA_CARD_H / 2;
      const dx = c2x - c1x;
      const dy = c2y - c1y;
      const dist = Math.hypot(dx, dy) || 1;
      const ux = dx / dist;
      const uy = dy / dist;

      const x1 = c1x + ux * (Math.abs(ux) > Math.abs(uy) ? AREA_CARD_W / 2 : (AREA_CARD_H / 2) / Math.max(0.01, Math.abs(uy)) * Math.abs(ux));
      const y1 = c1y + uy * (Math.abs(uy) >= Math.abs(ux) ? AREA_CARD_H / 2 : (AREA_CARD_W / 2) / Math.max(0.01, Math.abs(ux)) * Math.abs(uy));
      const x2 = c2x - ux * (Math.abs(ux) > Math.abs(uy) ? AREA_CARD_W / 2 : (AREA_CARD_H / 2) / Math.max(0.01, Math.abs(uy)) * Math.abs(ux));
      const y2 = c2y - uy * (Math.abs(uy) >= Math.abs(ux) ? AREA_CARD_H / 2 : (AREA_CARD_W / 2) / Math.max(0.01, Math.abs(ux)) * Math.abs(uy));

      const hasReverse = edgeLookup.has(e.target + "->" + e.source);
      const curveOffset = hasReverse ? 22 : (Math.abs(dx) < 10 || Math.abs(dy) < 10 ? 0 : 12);
      const nx = -uy;
      const ny = ux;
      const mx = (x1 + x2) / 2 + nx * curveOffset;
      const my = (y1 + y2) / 2 + ny * curveOffset;

      const d = `M ${{x1.toFixed(1)}} ${{y1.toFixed(1)}} Q ${{mx.toFixed(1)}} ${{my.toFixed(1)}} ${{x2.toFixed(1)}} ${{y2.toFixed(1)}}`;
      const stroke = e.hasCycle ? C.cycle : C.edgeMuted;
      const marker = e.hasCycle ? "url(#arrow-cycle)" : "url(#arrow-muted)";
      edgesLayer.appendChild(el("path", {{
        d,
        fill: "none",
        stroke,
        "stroke-width": Math.min(3, 1.1 + e.count * 0.2).toFixed(2),
        "marker-end": marker
      }}));

      // Midpoint of quadratic bezier at t=0.5.
      const lx = 0.25 * x1 + 0.5 * mx + 0.25 * x2;
      const ly = 0.25 * y1 + 0.5 * my + 0.25 * y2;
      const labelStr = String(e.count);
      const pillW = Math.max(20, labelStr.length * 8 + 10);
      const lg = el("g", {{ transform: `translate(${{lx.toFixed(1)}},${{ly.toFixed(1)}})` }});
      lg.appendChild(el("rect", {{
        x: -pillW / 2, y: -9, width: pillW, height: 18, rx: 9,
        fill: C.surface, stroke: e.hasCycle ? "#FED7AA" : C.borderStrong, "stroke-width": 1
      }}));
      const lt = el("text", {{
        x: 0, y: 4, "text-anchor": "middle",
        fill: e.hasCycle ? C.cycle : C.muted,
        "font-family": MONO, "font-size": 10.5, "font-weight": 600
      }});
      lt.textContent = labelStr;
      lg.appendChild(lt);
      edgesLayer.appendChild(lg);
    }}

    for (const name of areas) {{
      const info = areaData.areaInfo.get(name);
      const pos = posMap.get(name);
      const g = el("g", {{ class: "clickable", transform: `translate(${{pos.x}},${{pos.y}})` }});
      const borderColor = info.oversized > 0 ? "#FECACA" : (info.cycle > 0 ? "#FED7AA" : C.borderStrong);
      g.appendChild(el("rect", {{
        width: AREA_CARD_W, height: AREA_CARD_H, rx: 8, ry: 8,
        fill: C.surface, stroke: borderColor, "stroke-width": 1.2
      }}));

      const nameEl = el("text", {{
        x: 16, y: 28, fill: C.text,
        "font-family": MONO, "font-size": 13, "font-weight": 700
      }});
      nameEl.textContent = truncate(name, 26);
      g.appendChild(nameEl);

      const metaEl = el("text", {{
        x: 16, y: 50, fill: C.muted,
        "font-family": SANS, "font-size": 12
      }});
      metaEl.textContent = `파일 ${{info.files.length}}개 · 총 ${{info.totalLines.toLocaleString()}}줄`;
      g.appendChild(metaEl);

      let bx = 16;
      const chip = (label, fg, bg, bc) => {{
        const w = label.length * 6.8 + 14;
        g.appendChild(el("rect", {{
          x: bx, y: 66, width: w, height: 22, rx: 4,
          fill: bg, stroke: bc, "stroke-width": 1
        }}));
        const t = el("text", {{
          x: bx + w / 2, y: 81, "text-anchor": "middle",
          fill: fg, "font-family": MONO, "font-size": 10.5, "font-weight": 600
        }});
        t.textContent = label;
        g.appendChild(t);
        bx += w + 6;
      }};

      if (info.oversized > 0) chip(`>${{data.max_lines}} ${{info.oversized}}`, C.danger, C.dangerBg, "#FECACA");
      if (info.cycle > 0) chip(`순환 ${{info.cycle}}`, C.cycle, C.cycleBg, "#FED7AA");
      if (info.oversized === 0 && info.cycle === 0) chip("경고 없음", C.muted, "#F1F3F6", C.border);

      const titleTag = el("title");
      titleTag.textContent = `${{name}} 클릭 시 해당 영역 파일 보기`;
      g.appendChild(titleTag);

      g.addEventListener("click", () => {{
        activeArea = name;
        selectedPath = null;
        viewMode = "files";
        renderAll(true);
      }});
      nodesLayer.appendChild(g);
    }}

    if (autoFit) fitViewport(boundsW, boundsH);
  }}

  function buildFileNodes() {{
    const q = searchQuery.toLowerCase();
    const matchesSearch = (n) => {{
      if (!q) return true;
      return n.path.toLowerCase().includes(q) ||
        n.symbols.some(sym => sym.toLowerCase().includes(q));
    }};

    if (viewMode === "issues") {{
      const problemNodes = data.nodes.filter(n => n.oversized || n.in_cycle);
      if (problemNodes.length === 0) {{
        return {{ nodes: [], neighborSet: new Set(), problemCount: 0 }};
      }}
      const problemSet = new Set(problemNodes.map(n => n.path));
      const neighborSet = new Set();
      if (showNeighbors) {{
        for (const p of problemNodes) {{
          for (const dep of p.imports) {{
            if (!problemSet.has(dep) && nodeMap.has(dep)) neighborSet.add(dep);
          }}
          for (const caller of p.imported_by) {{
            if (!problemSet.has(caller) && nodeMap.has(caller)) neighborSet.add(caller);
          }}
        }}
      }}
      const combined = data.nodes
        .filter(n => problemSet.has(n.path) || neighborSet.has(n.path))
        .filter(matchesSearch);
      return {{ nodes: combined, neighborSet, problemCount: problemNodes.length }};
    }}

    const scoped = activeArea
      ? data.nodes.filter(n => areaData.nodeArea.get(n.path) === activeArea)
      : data.nodes;
    return {{ nodes: scoped.filter(matchesSearch), neighborSet: new Set(), problemCount: -1 }};
  }}

  function computeFileLayout(visibleNodes) {{
    const groups = new Map();
    for (const n of visibleNodes) {{
      const key = areaData.nodeArea.get(n.path) || n.folder;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(n);
    }}
    const keys = [...groups.keys()].sort((a, b) => a.localeCompare(b));
    const positions = new Map();
    const groupBoxes = [];
    const padX = 36;
    const padY = 56;
    const boxPad = 14;
    const headerH = 26;
    const rowGap = 12;
    const colGap = 40;
    const cols = Math.max(1, Math.min(4, Math.ceil(Math.sqrt(keys.length * 1.4))));

    const colItems = Array.from({{ length: cols }}, () => []);
    keys.forEach((k, idx) => colItems[idx % cols].push(k));

    let maxW = 0;
    let maxH = 0;

    for (let c = 0; c < cols; c++) {{
      let y = padY;
      const x = padX + c * (FILE_W + boxPad * 2 + colGap);
      for (const k of colItems[c]) {{
        const items = groups.get(k);
        const boxH = headerH + boxPad + items.length * FILE_H + Math.max(0, items.length - 1) * rowGap + boxPad;
        const boxW = FILE_W + boxPad * 2;
        groupBoxes.push({{ name: k, x, y, w: boxW, h: boxH, count: items.length }});
        items.forEach((n, rIdx) => {{
          const customKey = `${{viewMode}}:${{activeArea || "*"}}:${{n.path}}`;
          const defPos = {{ x: x + boxPad, y: y + headerH + boxPad + rIdx * (FILE_H + rowGap) }};
          positions.set(n.path, customPositions.get(customKey) || defPos);
        }});
        y += boxH + 24;
      }}
      maxW = Math.max(maxW, x + FILE_W + boxPad * 2 + padX);
      maxH = Math.max(maxH, y + 20);
    }}

    return {{ positions, groupBoxes, boundsW: maxW, boundsH: maxH }};
  }}

  function connectPath(p1, p2) {{
    const x1 = p1.x + FILE_W;
    const y1 = p1.y + FILE_H / 2;
    const x2 = p2.x;
    const y2 = p2.y + FILE_H / 2;
    if (Math.abs(p1.x - p2.x) < 1) {{
      const loopX = p1.x + FILE_W + 34;
      return `M ${{x1}} ${{y1}} C ${{loopX}} ${{y1}}, ${{loopX}} ${{y2}}, ${{p2.x + FILE_W}} ${{y2}}`;
    }}
    if (x2 < x1) {{
      const dx = Math.max(32, (x1 - x2) * 0.35);
      return `M ${{p1.x}} ${{y1}} C ${{p1.x - dx}} ${{y1}}, ${{p2.x + FILE_W + dx}} ${{y2}}, ${{p2.x + FILE_W}} ${{y2}}`;
    }}
    const dx = Math.max(28, (x2 - x1) * 0.45);
    return `M ${{x1}} ${{y1}} C ${{x1 + dx}} ${{y1}}, ${{x2 - dx}} ${{y2}}, ${{x2}} ${{y2}}`;
  }}

  function renderFileGraph(autoFit) {{
    groupsLayer.innerHTML = "";
    edgesLayer.innerHTML = "";
    nodesLayer.innerHTML = "";

    const {{ nodes: visibleNodes, neighborSet, problemCount }} = buildFileNodes();

    if (viewMode === "issues" && problemCount === 0) {{
      setEmpty(true, "경고 파일 없음", `>${{data.max_lines}}줄 초과 파일과 순환 의존 파일이 없습니다.`);
      return;
    }}
    if (visibleNodes.length === 0) {{
      setEmpty(true, "일치하는 파일 없음", "검색어나 영역 필터를 확인하세요.");
      return;
    }}
    setEmpty(false);

    const layout = computeFileLayout(visibleNodes);
    lastLayoutPositions = layout.positions;
    lastLayoutSize = {{ w: FILE_W, h: FILE_H }};

    for (const box of layout.groupBoxes) {{
      const g = el("g");
      g.appendChild(el("rect", {{
        x: box.x, y: box.y, width: box.w, height: box.h, rx: 8,
        fill: "#F3F4F6", stroke: C.border, "stroke-width": 1
      }}));
      const t = el("text", {{
        x: box.x + 12, y: box.y + 18,
        fill: C.muted, "font-family": MONO, "font-size": 11, "font-weight": 600
      }});
      t.textContent = `${{box.name}} (${{box.count}})`;
      g.appendChild(t);
      groupsLayer.appendChild(g);
    }}

    const visibleSet = new Set(visibleNodes.map(n => n.path));
    const hasFocus = Boolean(selectedPath && visibleSet.has(selectedPath));
    const imp = hasFocus ? computeImpact(selectedPath) : {{ outgoing: new Set(), impact1: new Set(), impact2: new Set() }};
    const relatedSet = new Set();
    if (hasFocus) {{
      relatedSet.add(selectedPath);
      imp.outgoing.forEach(p => relatedSet.add(p));
      imp.impact1.forEach(p => relatedSet.add(p));
      imp.impact2.forEach(p => relatedSet.add(p));
    }}

    for (const e of data.edges) {{
      if (!visibleSet.has(e.source) || !visibleSet.has(e.target)) continue;
      const p1 = layout.positions.get(e.source);
      const p2 = layout.positions.get(e.target);
      if (!p1 || !p2) continue;

      let kind = "normal";
      if (hasFocus) {{
        if (e.source === selectedPath && imp.outgoing.has(e.target)) kind = "out";
        else if (e.target === selectedPath && imp.impact1.has(e.source)) kind = "impact1";
        else if (imp.impact2.has(e.source) && (imp.impact1.has(e.target) || imp.impact2.has(e.target))) kind = "impact2";
      }}

      const isFocusEdge = kind !== "normal";
      const showCycleHint = viewMode === "issues" && e.in_cycle && !hasFocus;
      if (!isFocusEdge && !showAllEdges && !showCycleHint) continue;

      let stroke = C.edgeMuted;
      let marker = "url(#arrow-muted)";
      let sw = 1.0;
      let opacity = showAllEdges ? 0.35 : 0.7;

      if (kind === "out") {{ stroke = C.select; marker = "url(#arrow-out)"; sw = 1.8; opacity = 1; }}
      else if (kind === "impact1") {{ stroke = C.impact1; marker = "url(#arrow-impact1)"; sw = 1.9; opacity = 1; }}
      else if (kind === "impact2") {{ stroke = C.impact2; marker = "url(#arrow-impact2)"; sw = 1.5; opacity = 0.92; }}
      else if (showCycleHint || (e.in_cycle && showAllEdges)) {{ stroke = C.cycle; marker = "url(#arrow-cycle)"; sw = 1.4; opacity = hasFocus ? 0.14 : 0.8; }}
      else if (hasFocus) {{ opacity = 0.1; }}

      edgesLayer.appendChild(el("path", {{
        d: connectPath(p1, p2),
        fill: "none",
        stroke,
        "stroke-width": sw,
        "stroke-opacity": opacity,
        "marker-end": marker
      }}));
    }}

    for (const n of visibleNodes) {{
      const pos = layout.positions.get(n.path);
      const g = el("g", {{ class: "clickable", transform: `translate(${{pos.x}},${{pos.y}})` }});
      const isSelected = hasFocus && n.path === selectedPath;
      const isOut = hasFocus && imp.outgoing.has(n.path);
      const isImp1 = hasFocus && imp.impact1.has(n.path);
      const isImp2 = hasFocus && imp.impact2.has(n.path);
      const isNeighbor = neighborSet.has(n.path);

      let fill = C.surface;
      let stroke = C.borderStrong;
      let sw = 1;
      if (isSelected) {{ fill = C.selectBg; stroke = C.select; sw = 2; }}
      else if (isImp1) {{ fill = C.impact1Bg; stroke = C.impact1; sw = 1.6; }}
      else if (isImp2) {{ fill = C.impact2Bg; stroke = C.impact2; sw = 1.5; }}
      else if (isOut) {{ fill = C.selectBg; stroke = "#60A5FA"; sw = 1.5; }}
      else if (n.oversized) {{ stroke = C.danger; sw = 1.4; }}
      else if (n.in_cycle) {{ stroke = C.cycle; sw = 1.4; }}

      g.appendChild(el("rect", {{
        width: FILE_W, height: FILE_H, rx: 6, ry: 6,
        fill, stroke, "stroke-width": sw
      }}));

      const fileName = n.path.split("/").pop();
      const titleText = el("text", {{
        x: 11, y: 22, fill: C.text,
        "font-family": MONO, "font-size": 11.5, "font-weight": 600
      }});
      titleText.textContent = truncate(fileName, (n.oversized || n.in_cycle || isNeighbor) ? 20 : 26);
      g.appendChild(titleText);

      const subText = el("text", {{
        x: 11, y: 40, fill: C.muted,
        "font-family": MONO, "font-size": 10.5
      }});
      subText.textContent = `${{n.lines}}L · in:${{n.imported_by.length}} out:${{n.imports.length}}`;
      g.appendChild(subText);

      const addBadge = (label, fg, bg, bc, width) => {{
        const bx = FILE_W - width - 8;
        g.appendChild(el("rect", {{ x: bx, y: 8, width, height: 17, rx: 4, fill: bg, stroke: bc, "stroke-width": 1 }}));
        const bt = el("text", {{
          x: bx + width / 2, y: 20, "text-anchor": "middle",
          fill: fg, "font-family": MONO, "font-size": 9.5, "font-weight": 600
        }});
        bt.textContent = label;
        g.appendChild(bt);
      }};

      if (n.oversized) addBadge(`>${{data.max_lines}}`, C.danger, C.dangerBg, "#FECACA", 38);
      else if (n.in_cycle) addBadge("순환", C.cycle, C.cycleBg, "#FED7AA", 32);
      else if (isNeighbor && !hasFocus) addBadge("이웃", C.muted, "#F1F3F6", C.border, 32);

      if (hasFocus && !relatedSet.has(n.path)) {{
        g.classList.add("dimmed");
      }}

      const titleTag = el("title");
      titleTag.textContent = n.path;
      g.appendChild(titleTag);

      let moved = false;
      g.addEventListener("pointerdown", (ev) => {{
        ev.stopPropagation();
        moved = false;
        const startX = ev.clientX;
        const startY = ev.clientY;
        const origX = pos.x;
        const origY = pos.y;
        const customKey = `${{viewMode}}:${{activeArea || "*"}}:${{n.path}}`;
        const onMove = (me) => {{
          const dx = (me.clientX - startX) / scale;
          const dy = (me.clientY - startY) / scale;
          if (Math.abs(dx) > 3 || Math.abs(dy) > 3) moved = true;
          if (moved) {{
            customPositions.set(customKey, {{ x: origX + dx, y: origY + dy }});
            renderFileGraph(false);
          }}
        }};
        const onUp = () => {{
          window.removeEventListener("pointermove", onMove);
          window.removeEventListener("pointerup", onUp);
          if (!moved) {{
            selectedPath = n.path;
            renderHotspots();
            renderInspector();
            renderFileGraph(false);
          }}
        }};
        window.addEventListener("pointermove", onMove);
        window.addEventListener("pointerup", onUp);
      }});

      nodesLayer.appendChild(g);
    }}

    if (autoFit) fitViewport(layout.boundsW, layout.boundsH);
  }}

  function focusFile(path) {{
    if (!path || !nodeMap.has(path)) return;
    selectedPath = path;
    if (viewMode === "areas") {{
      viewMode = "files";
      activeArea = null;
    }} else if (viewMode === "files" && activeArea && areaData.nodeArea.get(path) !== activeArea) {{
      activeArea = null;
    }} else if (viewMode === "issues") {{
      const n = nodeMap.get(path);
      if (!n.oversized && !n.in_cycle) {{
        viewMode = "files";
        activeArea = null;
      }}
    }}
    renderAll(false);
    centerOn(path);
  }}

  function renderAll(autoFit) {{
    renderControls();
    renderHotspots();
    renderInspector();
    if (viewMode === "areas") renderAreaSummary(autoFit);
    else renderFileGraph(autoFit);
  }}

  document.querySelectorAll("button[data-mode]").forEach(btn => {{
    btn.addEventListener("click", () => {{
      const next = btn.getAttribute("data-mode");
      viewMode = next;
      if (next === "areas") activeArea = null;
      renderAll(true);
    }});
  }});

  document.getElementById("bc-back").addEventListener("click", () => {{
    activeArea = null;
    viewMode = "areas";
    renderAll(true);
  }});

  document.getElementById("bc-all").addEventListener("click", () => {{
    activeArea = null;
    viewMode = "files";
    renderAll(true);
  }});

  searchInput.addEventListener("input", (ev) => {{
    searchQuery = ev.target.value.trim();
    renderAll(false);
  }});

  toggleNeighbors.addEventListener("change", (ev) => {{
    showNeighbors = Boolean(ev.target.checked);
    renderFileGraph(true);
  }});

  toggleAllEdges.addEventListener("change", (ev) => {{
    showAllEdges = Boolean(ev.target.checked);
    renderFileGraph(false);
  }});

  document.getElementById("reset-view").addEventListener("click", () => {{
    selectedPath = null;
    searchQuery = "";
    searchInput.value = "";
    customPositions.clear();
    renderAll(true);
  }});

  canvasWrap.addEventListener("pointerdown", (ev) => {{
    if (ev.target !== svg && ev.target !== canvasWrap) return;
    canvasWrap.classList.add("dragging");
    const sx = ev.clientX, sy = ev.clientY;
    const ox = viewX, oy = viewY;
    const onMove = (me) => {{
      viewX = ox + (me.clientX - sx);
      viewY = oy + (me.clientY - sy);
      applyTransform();
    }};
    const onUp = () => {{
      canvasWrap.classList.remove("dragging");
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
    }};
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  }});

  canvasWrap.addEventListener("wheel", (ev) => {{
    ev.preventDefault();
    const factor = ev.deltaY < 0 ? 1.12 : 0.89;
    scale = Math.max(0.25, Math.min(3.0, scale * factor));
    applyTransform();
  }}, {{ passive: false }});

  window.addEventListener("resize", () => renderAll(true));
  renderAll(true);
}})();
</script>
</body>
</html>
"""


def _write_utf8_lf(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    with path.open("wb") as handle:
        handle.write(normalized.encode("utf-8"))


def write_outputs(data: dict[str, Any], out_dir: Path) -> None:
    """Write code-map.json, CODE_MAP.md, and code-map.html as UTF-8 LF."""
    _write_utf8_lf(out_dir / "code-map.json", json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    _write_utf8_lf(out_dir / "CODE_MAP.md", render_markdown(data))
    _write_utf8_lf(out_dir / "code-map.html", render_html(data))


def _format_impact_report(target: str, impact: dict[str, list[str]]) -> str:
    lines = [f"대상: {target}", ""]
    lines.append(f"1차 역의존 (직접 참조: {len(impact['direct'])}개)")
    if impact["direct"]:
        for path in impact["direct"]:
            lines.append(f"  - {path}")
    else:
        lines.append("  - 없음")

    lines.append("")
    lines.append(f"2차 역의존 (간접 참조: {len(impact['indirect'])}개)")
    if impact["indirect"]:
        for path in impact["indirect"]:
            lines.append(f"  - {path}")
    else:
        lines.append("  - 없음")
    return "\n".join(lines) + "\n"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Generate lightweight code map, diagnostics, and impact report."
    )
    parser.add_argument(
        "--project",
        default=".",
        help="Target project root directory (default: current directory).",
    )
    parser.add_argument(
        "--out-dir",
        default=".vibe-core-41/map",
        help="Output directory relative to --project or absolute path (default: .vibe-core-41/map).",
    )
    parser.add_argument(
        "--max-lines",
        type=int,
        default=700,
        help="Line-count threshold for oversized file warning (default: 700).",
    )
    parser.add_argument(
        "--impact",
        default=None,
        help="Relative path to inspect 1st/2nd-degree reverse dependencies and exit.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    project_root = Path(args.project).resolve()
    raw_out_dir = Path(args.out_dir)
    out_dir = raw_out_dir if raw_out_dir.is_absolute() else project_root / raw_out_dir

    try:
        data = build_code_map(project_root, max_lines=args.max_lines)
        if args.impact is not None:
            target = _normalize_rel_path(args.impact, project_root)
            node_paths = {node["path"] for node in data["nodes"]}
            if target not in node_paths:
                raise CodeMapError(f"Target file not found in scanned project: {target}")
            incoming = {
                node["path"]: set(node["imported_by"]) for node in data["nodes"]
            }
            impact = compute_impact(incoming, target)
            sys.stdout.buffer.write(_format_impact_report(target, impact).encode("utf-8"))
            sys.stdout.buffer.flush()
            return 0

        write_outputs(data, out_dir)
        summary = data["summary"]
        message = (
            f"[code_map] files={summary['total_files']} lines={summary['total_lines']} "
            f"edges={summary['total_edges']} oversized={summary['oversized_count']} "
            f"cycles={summary['cycle_count']} out={out_dir}\n"
        )
        sys.stdout.buffer.write(message.encode("utf-8"))
        sys.stdout.buffer.flush()
        return 0
    except CodeMapError as exc:
        sys.stderr.write(f"[code_map] ERROR: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
