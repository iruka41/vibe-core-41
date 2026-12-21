"""Unit tests for core/tools/code_map.py."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
CODE_MAP = REPO_ROOT / "core" / "tools" / "code_map.py"


def _write_text(path: Path, text: str, *, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding=encoding, newline="\n") as handle:
        handle.write(text)


def _run_code_map(*args: str, use_s: bool = False) -> subprocess.CompletedProcess[bytes]:
    cmd = [sys.executable]
    if use_s:
        cmd.append("-S")
    cmd.extend([str(CODE_MAP), *args])
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


class CodeMapTests(unittest.TestCase):
    def test_python_and_js_ts_parsing_and_ignored_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_text(
                root / "pkg" / "__init__.py",
                "from .helpers import helper_fn\n",
                encoding="utf-8-sig",
            )
            _write_text(
                root / "pkg" / "helpers.py",
                "class Helper:\n    pass\n\ndef helper_fn():\n    return 1\n\nasync def fetch_async():\n    return 2\n",
            )
            _write_text(
                root / "app.py",
                "import os\nfrom pkg import helpers\nfrom pkg.helpers import Helper\n\ndef main():\n    return Helper()\n",
            )
            _write_text(
                root / "web" / "utils.ts",
                "export const VERSION = '1.0';\n"
                "export function greet(name: string) { return `http://example.com/${name}`; }\n"
                "export type UserId = string;\n"
                "// import './ignored_comment';\n"
                "/* require('./also_ignored'); */\n"
                "const local = 1;\n"
                "export { local as renamedLocal };\n",
            )
            _write_text(
                root / "web" / "components" / "index.tsx",
                "import { greet } from '../utils.js';\n"
                "export default class Button {}\n"
                "export { greet };\n",
            )
            _write_text(
                root / "web" / "entry.mjs",
                "const mod = require('./utils');\n"
                "import './components';\n"
                "export async function boot() { return mod; }\n",
            )

            # Ignored directories must not appear in the map.
            for ignored in (
                "node_modules/lib/index.js",
                ".venv/lib/mod.py",
                ".agents/tools/skip.py",
                ".vibe-core-41/internal.py",
                "__pycache__/cached.py",
                "dist/bundle.js",
                ".next/chunk.js",
            ):
                _write_text(root / ignored, "export const skip = true;\n")

            proc = _run_code_map("--project", str(root), use_s=True)
            self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode("utf-8", errors="replace"))

            data = json.loads((root / ".vibe-core-41" / "map" / "code-map.json").read_text(encoding="utf-8"))
            nodes = {node["path"]: node for node in data["nodes"]}
            self.assertEqual(
                sorted(nodes.keys()),
                [
                    "app.py",
                    "pkg/__init__.py",
                    "pkg/helpers.py",
                    "web/components/index.tsx",
                    "web/entry.mjs",
                    "web/utils.ts",
                ],
            )

            self.assertEqual(nodes["pkg/helpers.py"]["symbols"], ["Helper", "helper_fn", "fetch_async"])
            self.assertEqual(nodes["app.py"]["imports"], ["pkg/helpers.py"])
            self.assertEqual(nodes["pkg/__init__.py"]["imports"], ["pkg/helpers.py"])

            self.assertEqual(
                nodes["web/utils.ts"]["symbols"],
                ["VERSION", "greet", "UserId", "renamedLocal"],
            )
            self.assertEqual(nodes["web/utils.ts"]["imports"], [])
            self.assertEqual(nodes["web/components/index.tsx"]["symbols"], ["Button", "greet"])
            self.assertEqual(nodes["web/components/index.tsx"]["imports"], ["web/utils.ts"])
            self.assertEqual(
                nodes["web/entry.mjs"]["imports"],
                ["web/components/index.tsx", "web/utils.ts"],
            )

    def test_oversized_file_and_cycle_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 701 lines exceeds default 700.
            _write_text(root / "big.py", "\n".join(f"x_{i} = {i}" for i in range(701)) + "\n")
            _write_text(root / "a.py", "import b\n\ndef fa():\n    pass\n")
            _write_text(root / "b.py", "import a\n\ndef fb():\n    pass\n")
            _write_text(root / "ts" / "c1.ts", "import './c2';\nexport const C1 = 1;\n")
            _write_text(root / "ts" / "c2.ts", "import './c3';\nexport const C2 = 2;\n")
            _write_text(root / "ts" / "c3.ts", "import './c1';\nexport const C3 = 3;\n")

            proc = _run_code_map("--project", str(root))
            self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode("utf-8", errors="replace"))

            data = json.loads((root / ".vibe-core-41" / "map" / "code-map.json").read_text(encoding="utf-8"))
            self.assertEqual(data["summary"]["oversized_count"], 1)
            self.assertEqual(data["warnings"]["oversized_files"], [{"path": "big.py", "lines": 701}])
            self.assertEqual(
                data["warnings"]["cycles"],
                [
                    ["a.py", "b.py", "a.py"],
                    ["ts/c1.ts", "ts/c2.ts", "ts/c3.ts", "ts/c1.ts"],
                ],
            )
            edges = {(e["source"], e["target"]): e["in_cycle"] for e in data["edges"]}
            self.assertTrue(edges[("a.py", "b.py")])
            self.assertTrue(edges[("ts/c2.ts", "ts/c3.ts")])

            # Custom --max-lines threshold picks up small files too.
            custom_out = root / "custom-map"
            proc_custom = _run_code_map(
                "--project", str(root), "--out-dir", str(custom_out), "--max-lines", "3"
            )
            self.assertEqual(proc_custom.returncode, 0, msg=proc_custom.stderr.decode("utf-8"))
            custom_data = json.loads((custom_out / "code-map.json").read_text(encoding="utf-8"))
            self.assertEqual(custom_data["summary"]["oversized_count"], 3)

    def test_impact_first_and_second_degree_reverse_deps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_text(root / "core" / "base.py", "def base():\n    return 1\n")
            _write_text(root / "mid" / "service.py", "from core.base import base\n")
            _write_text(root / "mid" / "util.py", "from core.base import base\n")
            _write_text(root / "app" / "api.py", "from mid.service import base\n")
            _write_text(root / "app" / "cli.py", "from app.api import base\n")
            _write_text(root / "app" / "isolated.py", "x = 1\n")

            proc = _run_code_map("--project", str(root), "--impact", r".\core\base.py")
            self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode("utf-8", errors="replace"))
            out = proc.stdout.decode("utf-8")
            self.assertIn("대상: core/base.py", out)
            self.assertIn("1차 역의존 (직접 참조: 2개)", out)
            self.assertIn("- mid/service.py", out)
            self.assertIn("- mid/util.py", out)
            self.assertIn("2차 역의존 (간접 참조: 2개)", out)
            self.assertIn("- app/api.py", out)
            self.assertIn("- app/cli.py", out)
            self.assertNotIn("app/isolated.py", out)
            # --impact must not write output files.
            self.assertFalse((root / ".vibe-core-41" / "map").exists())

            proc_missing = _run_code_map("--project", str(root), "--impact", "nope.py")
            self.assertEqual(proc_missing.returncode, 2)
            self.assertIn("Target file not found", proc_missing.stderr.decode("utf-8"))

    def test_generated_markdown_and_self_contained_html(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_text(root / "big.py", "\n".join(f"v{i} = {i}" for i in range(705)) + "\n")
            _write_text(root / "main.py", "import big\n\ndef run():\n    pass\n")
            _write_text(root / "tag.py", "def render():\n    return '</script>'\n")

            proc = _run_code_map("--project", str(root))
            self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode("utf-8", errors="replace"))

            out_dir = root / ".vibe-core-41" / "map"
            md_path = out_dir / "CODE_MAP.md"
            html_path = out_dir / "code-map.html"
            json_path = out_dir / "code-map.json"

            for path in (json_path, md_path, html_path):
                raw = path.read_bytes()
                self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), msg=str(path))
                self.assertNotIn(b"\r", raw, msg=str(path))

            md_text = md_path.read_text(encoding="utf-8")
            self.assertIn("## 전체 통계", md_text)
            self.assertIn("## 경고", md_text)
            self.assertIn("700줄 초과 파일", md_text)
            self.assertIn("```mermaid", md_text)
            self.assertIn("flowchart LR", md_text)
            self.assertIn("## 폴더별 구조", md_text)
            self.assertIn("`big.py`", md_text)

            html_text = html_path.read_text(encoding="utf-8")
            # No external CDN script/stylesheet references.
            self.assertIsNone(re.search(r'<script[^>]+src=["\']https?://', html_text, re.IGNORECASE))
            self.assertIsNone(re.search(r'<link[^>]+href=["\']https?://', html_text, re.IGNORECASE))
            self.assertIn('id="code-map-data"', html_text)
            # 3 view modes, issue mode controls, focus mode, hotspots, and light theme tokens.
            for expected in (
                "영역 요약",
                "문제만 보기",
                "파일 전체",
                "직접 연결된 이웃 파일 함께 보기",
                "경고 파일 없음",
                "전체 선 표시",
                "참조하는 파일",
                "1차 영향(직접)",
                "2차 영향(간접)",
                "핵심 허브",
                "경로 또는 심볼 검색...",
                "#F7F8FA",
                "#FFFFFF",
                "#E2E5EA",
                "#16181D",
            ):
                self.assertIn(expected, html_text)

            self.assertNotIn("radial-gradient", html_text)
            self.assertIn('data.nodes.length > 20 ? "areas" : "files"', html_text)

            match = re.search(
                r'<script id="code-map-data" type="application/json">(.*?)</script>',
                html_text,
                re.DOTALL,
            )
            self.assertIsNotNone(match)
            assert match is not None
            embedded = json.loads(match.group(1))
            self.assertEqual(embedded["summary"]["oversized_count"], 1)

    def test_large_project_html_embeds_all_nodes_for_area_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for idx in range(24):
                area = f"area_{idx % 4}"
                _write_text(
                    root / area / f"mod_{idx:02d}.py",
                    f"def fn_{idx}():\n    return {idx}\n",
                )

            proc = _run_code_map("--project", str(root))
            self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode("utf-8", errors="replace"))
            html_text = (root / ".vibe-core-41" / "map" / "code-map.html").read_text(encoding="utf-8")
            match = re.search(
                r'<script id="code-map-data" type="application/json">(.*?)</script>',
                html_text,
                re.DOTALL,
            )
            self.assertIsNotNone(match)
            assert match is not None
            embedded = json.loads(match.group(1))
            self.assertEqual(embedded["summary"]["total_files"], 24)
            self.assertGreater(embedded["summary"]["total_files"], 20)
            self.assertIn('data.nodes.length > 20 ? "areas" : "files"', html_text)

    def test_broken_python_syntax_does_not_abort_scan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_text(root / "broken.py", "def bad(:\n    pass\n")
            _write_text(root / "good.py", "def ok():\n    return True\n")

            proc = _run_code_map("--project", str(root))
            self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode("utf-8", errors="replace"))
            data = json.loads((root / ".vibe-core-41" / "map" / "code-map.json").read_text(encoding="utf-8"))
            nodes = {n["path"]: n for n in data["nodes"]}
            self.assertEqual(nodes["broken.py"]["symbols"], [])
            self.assertEqual(nodes["broken.py"]["imports"], [])
            self.assertEqual(nodes["good.py"]["symbols"], ["ok"])


if __name__ == "__main__":
    unittest.main()
