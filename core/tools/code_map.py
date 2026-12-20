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
        ".vibe-core",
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
    --bg: #0f172a;
    --panel: #111827;
    --card: #1e293b;
    --border: #334155;
    --text: #e2e8f0;
    --muted: #94a3b8;
    --accent: #38bdf8;
    --danger: #ef4444;
    --warn: #f59e0b;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg);
    color: var(--text);
    height: 100vh;
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }}
  header {{
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 10px 16px;
    background: var(--panel);
    border-bottom: 1px solid var(--border);
    flex-wrap: wrap;
  }}
  header h1 {{
    margin: 0;
    font-size: 15px;
    font-weight: 600;
    white-space: nowrap;
  }}
  .stats {{
    display: flex;
    gap: 10px;
    font-size: 12px;
    color: var(--muted);
  }}
  .stats strong {{ color: var(--text); }}
  .stats .badge-danger {{ color: #fca5a5; }}
  .stats .badge-warn {{ color: #fcd34d; }}
  .controls {{
    margin-left: auto;
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }}
  input[type="search"] {{
    background: var(--card);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 5px 10px;
    font-size: 12px;
    width: 220px;
  }}
  button.filter-btn {{
    background: var(--card);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 5px 10px;
    font-size: 12px;
    cursor: pointer;
  }}
  button.filter-btn.active {{
    background: #0284c7;
    border-color: var(--accent);
    color: #fff;
  }}
  main {{
    flex: 1;
    display: flex;
    min-height: 0;
  }}
  #canvas-wrap {{
    flex: 1;
    position: relative;
    overflow: hidden;
    background: radial-gradient(circle at top left, #1e293b 0%, #0f172a 60%);
    cursor: grab;
  }}
  #canvas-wrap.dragging {{ cursor: grabbing; }}
  svg {{
    width: 100%;
    height: 100%;
    display: block;
    user-select: none;
  }}
  #inspector {{
    width: 340px;
    background: var(--panel);
    border-left: 1px solid var(--border);
    padding: 16px;
    overflow-y: auto;
    font-size: 13px;
  }}
  #inspector h2 {{
    margin: 0 0 8px 0;
    font-size: 14px;
    word-break: break-all;
  }}
  .meta-row {{
    display: flex;
    gap: 8px;
    flex-wrap: wrap;
    margin-bottom: 12px;
  }}
  .pill {{
    display: inline-block;
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 11px;
    background: var(--card);
    border: 1px solid var(--border);
  }}
  .pill.danger {{
    background: rgba(239, 68, 68, 0.2);
    border-color: var(--danger);
    color: #fca5a5;
  }}
  .pill.warn {{
    background: rgba(245, 158, 11, 0.2);
    border-color: var(--warn);
    color: #fcd34d;
  }}
  .section {{
    margin-top: 14px;
    padding-top: 10px;
    border-top: 1px solid var(--border);
  }}
  .section h3 {{
    margin: 0 0 6px 0;
    font-size: 12px;
    color: var(--muted);
    font-weight: 600;
  }}
  ul.link-list {{
    margin: 0;
    padding-left: 16px;
    list-style: disc;
  }}
  ul.link-list li {{
    margin-bottom: 4px;
    word-break: break-all;
  }}
  a.node-link {{
    color: var(--accent);
    text-decoration: none;
    cursor: pointer;
  }}
  a.node-link:hover {{ text-decoration: underline; }}
  .sym-list {{
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
  }}
  .sym {{
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 11px;
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 4px;
    padding: 2px 6px;
  }}
  .legend {{
    position: absolute;
    left: 12px;
    bottom: 12px;
    background: rgba(17, 24, 39, 0.9);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 8px 10px;
    font-size: 11px;
    color: var(--muted);
    display: flex;
    gap: 12px;
    flex-wrap: wrap;
    pointer-events: none;
  }}
  .legend-dot {{
    display: inline-block;
    width: 9px;
    height: 9px;
    border-radius: 50%;
    margin-right: 4px;
    vertical-align: middle;
  }}
  .empty-hint {{ color: var(--muted); font-size: 12px; }}
  .node-rect {{ cursor: pointer; transition: stroke-width 0.12s; }}
  .node-dim {{ opacity: 0.22; }}
  .edge-dim {{ opacity: 0.1; }}
  .edge-highlight {{ opacity: 1 !important; stroke-width: 2.2px !important; }}
</style>
</head>
<body>
<header>
  <h1 id="title">CODE_MAP</h1>
  <div class="stats" id="stats"></div>
  <div class="controls">
    <input id="search" type="search" placeholder="경로 또는 심볼 검색..." />
    <button class="filter-btn active" data-filter="all">전체</button>
    <button class="filter-btn" data-filter="oversized">초과 파일</button>
    <button class="filter-btn" data-filter="cycle">순환 의존</button>
    <button class="filter-btn" id="reset-view">뷰 초기화</button>
  </div>
</header>
<main>
  <div id="canvas-wrap">
    <svg id="graph" xmlns="http://www.w3.org/2000/svg">
      <defs>
        <marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="#64748b"></path>
        </marker>
        <marker id="arrow-cycle" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="#f59e0b"></path>
        </marker>
        <marker id="arrow-active" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="#38bdf8"></path>
        </marker>
      </defs>
      <g id="viewport">
        <g id="edges"></g>
        <g id="nodes"></g>
      </g>
    </svg>
    <div class="legend" id="legend"></div>
  </div>
  <aside id="inspector">
    <div class="empty-hint">노드를 클릭하면 줄 수, 심볼, 호출/피호출 관계를 표시합니다.</div>
  </aside>
</main>
<script id="code-map-data" type="application/json">{embedded_json}</script>
<script>
(() => {{
  const data = JSON.parse(document.getElementById("code-map-data").textContent);
  const PALETTE = [
    "#38bdf8", "#a78bfa", "#34d399", "#fb7185",
    "#60a5fa", "#f472b6", "#2dd4bf", "#facc15",
    "#c084fc", "#4ade80", "#f97316", "#818cf8"
  ];
  const NODE_W = 210;
  const NODE_H = 54;
  const COL_GAP = 70;
  const ROW_GAP = 28;
  const SVG_NS = "http://www.w3.org/2000/svg";

  document.getElementById("title").textContent = "CODE_MAP — " + data.project;
  const s = data.summary;
  const statsEl = document.getElementById("stats");
  statsEl.innerHTML =
    `<span>파일 <strong>${{s.total_files}}</strong></span>` +
    `<span>줄 <strong>${{s.total_lines}}</strong></span>` +
    `<span>간선 <strong>${{s.total_edges}}</strong></span>` +
    `<span class="${{s.oversized_count ? "badge-danger" : ""}}">>${{data.max_lines}}줄 <strong>${{s.oversized_count}}</strong></span>` +
    `<span class="${{s.cycle_count ? "badge-warn" : ""}}">순환 <strong>${{s.cycle_count}}</strong></span>`;

  const folders = [...new Set(data.nodes.map(n => n.folder))].sort();
  const folderColor = new Map();
  folders.forEach((f, i) => folderColor.set(f, PALETTE[i % PALETTE.length]));

  const positions = new Map();
  const nodeMap = new Map();
  const byFolder = new Map();
  for (const n of data.nodes) {{
    nodeMap.set(n.path, n);
    if (!byFolder.has(n.folder)) byFolder.set(n.folder, []);
    byFolder.get(n.folder).push(n);
  }}
  folders.forEach((folder, colIdx) => {{
    const items = byFolder.get(folder);
    items.forEach((n, rowIdx) => {{
      positions.set(n.path, {{
        x: 40 + colIdx * (NODE_W + COL_GAP),
        y: 40 + rowIdx * (NODE_H + ROW_GAP)
      }});
    }});
  }});

  const legend = document.getElementById("legend");
  legend.innerHTML =
    folders.slice(0, 8).map(f =>
      `<span><span class="legend-dot" style="background:${{folderColor.get(f)}}"></span>${{escapeHtml(f)}}</span>`
    ).join("") +
    `<span><span class="legend-dot" style="background:#ef4444"></span>>${{data.max_lines}}줄</span>` +
    `<span><span class="legend-dot" style="background:#f59e0b"></span>순환 의존</span>`;

  const svg = document.getElementById("graph");
  const viewport = document.getElementById("viewport");
  const edgesLayer = document.getElementById("edges");
  const nodesLayer = document.getElementById("nodes");
  const inspector = document.getElementById("inspector");
  const canvasWrap = document.getElementById("canvas-wrap");

  let viewX = 0, viewY = 0, scale = 1;
  let activeFilter = "all";
  let searchQuery = "";
  let selectedPath = null;

  function escapeHtml(text) {{
    return String(text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }}

  function el(tag, attrs = {{}}) {{
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    return node;
  }}

  function applyTransform() {{
    viewport.setAttribute("transform", `translate(${{viewX}},${{viewY}}) scale(${{scale}})`);
  }}

  function matchesFilter(n) {{
    if (activeFilter === "oversized" && !n.oversized) return false;
    if (activeFilter === "cycle" && !n.in_cycle) return false;
    if (searchQuery) {{
      const q = searchQuery.toLowerCase();
      const hitPath = n.path.toLowerCase().includes(q);
      const hitSym = n.symbols.some(sym => sym.toLowerCase().includes(q));
      if (!hitPath && !hitSym) return false;
    }}
    return true;
  }}

  function edgePath(src, dst) {{
    const p1 = positions.get(src);
    const p2 = positions.get(dst);
    const x1 = p1.x + NODE_W;
    const y1 = p1.y + NODE_H / 2;
    const x2 = p2.x;
    const y2 = p2.y + NODE_H / 2;
    if (Math.abs(p1.x - p2.x) < 1) {{
      const loopX = p1.x + NODE_W + 46;
      return `M ${{x1}} ${{y1}} C ${{loopX}} ${{y1}}, ${{loopX}} ${{y2}}, ${{p2.x + NODE_W}} ${{y2}}`;
    }}
    if (x2 < x1) {{
      const dx = Math.max(40, (x1 - x2) * 0.35);
      return `M ${{p1.x}} ${{y1}} C ${{p1.x - dx}} ${{y1}}, ${{p2.x + NODE_W + dx}} ${{y2}}, ${{p2.x + NODE_W}} ${{y2}}`;
    }}
    const dx = Math.max(36, (x2 - x1) * 0.45);
    return `M ${{x1}} ${{y1}} C ${{x1 + dx}} ${{y1}}, ${{x2 - dx}} ${{y2}}, ${{x2}} ${{y2}}`;
  }}

  function render() {{
    edgesLayer.innerHTML = "";
    nodesLayer.innerHTML = "";

    const visibleSet = new Set(data.nodes.filter(matchesFilter).map(n => n.path));
    const relatedSet = new Set();
    if (selectedPath && nodeMap.has(selectedPath)) {{
      const sel = nodeMap.get(selectedPath);
      relatedSet.add(sel.path);
      sel.imports.forEach(p => relatedSet.add(p));
      sel.imported_by.forEach(p => relatedSet.add(p));
    }}

    for (const e of data.edges) {{
      const isActive = selectedPath && (e.source === selectedPath || e.target === selectedPath);
      const bothVisible = visibleSet.has(e.source) && visibleSet.has(e.target);
      const stroke = isActive ? "#38bdf8" : (e.in_cycle ? "#f59e0b" : "#64748b");
      const marker = isActive ? "url(#arrow-active)" : (e.in_cycle ? "url(#arrow-cycle)" : "url(#arrow)");
      const path = el("path", {{
        d: edgePath(e.source, e.target),
        fill: "none",
        stroke,
        "stroke-width": e.in_cycle ? "1.8" : "1.2",
        "marker-end": marker
      }});
      if (!bothVisible || (selectedPath && !isActive)) path.classList.add("edge-dim");
      if (isActive) path.classList.add("edge-highlight");
      edgesLayer.appendChild(path);
    }}

    for (const n of data.nodes) {{
      const pos = positions.get(n.path);
      const g = el("g", {{ transform: `translate(${{pos.x}},${{pos.y}})` }});
      const color = folderColor.get(n.folder) || "#38bdf8";
      const isSelected = n.path === selectedPath;
      const stroke = isSelected ? "#ffffff" : (n.oversized ? "#ef4444" : (n.in_cycle ? "#f59e0b" : color));
      const rect = el("rect", {{
        class: "node-rect",
        width: NODE_W,
        height: NODE_H,
        rx: 8,
        ry: 8,
        fill: "#1e293b",
        stroke,
        "stroke-width": isSelected ? "2.6" : ((n.oversized || n.in_cycle) ? "2.0" : "1.3")
      }});
      g.appendChild(rect);

      const bar = el("rect", {{
        width: 5,
        height: NODE_H,
        rx: 4,
        fill: color
      }});
      g.appendChild(bar);

      const fileName = n.path.split("/").pop();
      const titleText = el("text", {{
        x: 14,
        y: 22,
        fill: "#f1f5f9",
        "font-size": 12,
        "font-weight": 600
      }});
      titleText.textContent = fileName.length > 22 ? fileName.slice(0, 21) + "…" : fileName;
      g.appendChild(titleText);

      const subText = el("text", {{
        x: 14,
        y: 40,
        fill: "#94a3b8",
        "font-size": 10.5
      }});
      subText.textContent = `${{n.folder}} · ${{n.lines}}줄 · ${{n.symbols.length}}심볼`;
      g.appendChild(subText);

      if (n.oversized) {{
        const badge = el("rect", {{
          x: NODE_W - 58,
          y: 6,
          width: 52,
          height: 16,
          rx: 8,
          fill: "#dc2626"
        }});
        const badgeText = el("text", {{
          x: NODE_W - 32,
          y: 17,
          fill: "#fff",
          "font-size": 9.5,
          "font-weight": 700,
          "text-anchor": "middle"
        }});
        badgeText.textContent = `>${{data.max_lines}}`;
        g.appendChild(badge);
        g.appendChild(badgeText);
      }} else if (n.in_cycle) {{
        const badge = el("rect", {{
          x: NODE_W - 44,
          y: 6,
          width: 38,
          height: 16,
          rx: 8,
          fill: "#d97706"
        }});
        const badgeText = el("text", {{
          x: NODE_W - 25,
          y: 17,
          fill: "#fff",
          "font-size": 9.5,
          "font-weight": 700,
          "text-anchor": "middle"
        }});
        badgeText.textContent = "순환";
        g.appendChild(badge);
        g.appendChild(badgeText);
      }}

      const titleTag = el("title");
      titleTag.textContent = n.path;
      g.appendChild(titleTag);

      if (!visibleSet.has(n.path) || (selectedPath && !relatedSet.has(n.path))) {{
        g.classList.add("node-dim");
      }}

      let moved = false;
      g.addEventListener("pointerdown", (ev) => {{
        ev.stopPropagation();
        moved = false;
        const startX = ev.clientX;
        const startY = ev.clientY;
        const origin = positions.get(n.path);
        const origX = origin.x;
        const origY = origin.y;
        const onMove = (me) => {{
          const dx = (me.clientX - startX) / scale;
          const dy = (me.clientY - startY) / scale;
          if (Math.abs(dx) > 3 || Math.abs(dy) > 3) moved = true;
          positions.set(n.path, {{ x: origX + dx, y: origY + dy }});
          render();
        }};
        const onUp = () => {{
          window.removeEventListener("pointermove", onMove);
          window.removeEventListener("pointerup", onUp);
          if (!moved) selectNode(n.path);
        }};
        window.addEventListener("pointermove", onMove);
        window.addEventListener("pointerup", onUp);
      }});

      nodesLayer.appendChild(g);
    }}
  }}

  function selectNode(path) {{
    selectedPath = path;
    const n = nodeMap.get(path);
    if (!n) return;

    const badges = [
      `<span class="pill">${{escapeHtml(n.language)}}</span>`,
      `<span class="pill">${{n.lines}}줄</span>`,
    ];
    if (n.oversized) badges.push(`<span class="pill danger">>${{data.max_lines}}줄 초과</span>`);
    if (n.in_cycle) badges.push(`<span class="pill warn">순환 의존</span>`);

    const symsHtml = n.symbols.length
      ? n.symbols.map(sym => `<span class="sym">${{escapeHtml(sym)}}</span>`).join("")
      : `<span class="empty-hint">추출된 심볼 없음</span>`;

    const importsHtml = n.imports.length
      ? n.imports.map(p => `<li><a class="node-link" data-jump="${{escapeHtml(p)}}">${{escapeHtml(p)}}</a></li>`).join("")
      : `<li class="empty-hint">없음</li>`;

    const callersHtml = n.imported_by.length
      ? n.imported_by.map(p => `<li><a class="node-link" data-jump="${{escapeHtml(p)}}">${{escapeHtml(p)}}</a></li>`).join("")
      : `<li class="empty-hint">없음</li>`;

    inspector.innerHTML =
      `<h2>${{escapeHtml(n.path)}}</h2>` +
      `<div class="meta-row">${{badges.join("")}}</div>` +
      `<div class="section"><h3>심볼 (${{n.symbols.length}})</h3><div class="sym-list">${{symsHtml}}</div></div>` +
      `<div class="section"><h3>이 파일이 부르는 파일 (${{n.imports.length}})</h3><ul class="link-list">${{importsHtml}}</ul></div>` +
      `<div class="section"><h3>이 파일을 부르는 파일 (${{n.imported_by.length}})</h3><ul class="link-list">${{callersHtml}}</ul></div>`;

    inspector.querySelectorAll("a[data-jump]").forEach(a => {{
      a.addEventListener("click", () => selectNode(a.getAttribute("data-jump")));
    }});
    render();
  }}

  document.getElementById("search").addEventListener("input", (ev) => {{
    searchQuery = ev.target.value.trim();
    render();
  }});

  document.querySelectorAll("button[data-filter]").forEach(btn => {{
    btn.addEventListener("click", () => {{
      document.querySelectorAll("button[data-filter]").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      activeFilter = btn.getAttribute("data-filter");
      render();
    }});
  }});

  document.getElementById("reset-view").addEventListener("click", () => {{
    viewX = 0; viewY = 0; scale = 1; selectedPath = null;
    inspector.innerHTML = `<div class="empty-hint">노드를 클릭하면 줄 수, 심볼, 호출/피호출 관계를 표시합니다.</div>`;
    applyTransform();
    render();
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

  applyTransform();
  render();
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
        default=".vibe-core/map",
        help="Output directory relative to --project or absolute path (default: .vibe-core/map).",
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
