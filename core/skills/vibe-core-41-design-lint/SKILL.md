---
name: vibe-core-41-design-lint
description: >-
  UI 화면이나 스타일(.html, .css, .scss, .jsx, .tsx, .vue, .svelte)을 새로 만들거나 크게 수정한 뒤
  design_lint.py로 안티-AI-슬롭 경고를 정적 점검·정리할 때 사용하는 스킬.
---

# vibe-core-41-design-lint

UI 작업 완료 직전에 정적 점검기(`design_lint.py`)를 실행해 습관성 AI 디자인 기본값 경고를 확인하고, 프로젝트 기존 기준이나 사용자 요청으로 의도된 항목이 아니면 정리한다.

## 1. 실행 스크립트 선택

1. `.agents/tools/design_lint.py`가 있으면 우선 사용한다.
2. 없으면 서브모듈 경로인 `.harness/core/tools/design_lint.py`(또는 `.agents/` 기준 `../.harness/core/tools/design_lint.py`)를 사용한다.
3. OS에 따라 Windows는 `python`, macOS/Linux는 `python3`를 사용한다.

## 2. 실행 명령

```bash
# 변경된 UI 파일만 점검 (권장)
python .agents/tools/design_lint.py --project . --changed

# 전체 UI 파일 점검
python .agents/tools/design_lint.py --project .

# JSON 출력 또는 엄격 모드(경고 있으면 exit 1)
python .agents/tools/design_lint.py --project . --changed --json
python .agents/tools/design_lint.py --project . --changed --strict

# 기존 프로젝트 도입 시 기준선 저장 및 신규 경고만 검사
python .agents/tools/design_lint.py --project . --write-baseline .vibe-core-41/design-lint-baseline.json
python .agents/tools/design_lint.py --project . --baseline .vibe-core-41/design-lint-baseline.json
```

## 3. 정리 원칙

- 프로젝트의 기존 디자인 토큰·문서(`DESIGN.md` 등)와 사용자 요청이 항상 우선한다.
- 의도되지 않은 `transition-all`, `gradient-text`, `purple-gradient`, `neon-glow`, `decorative-radial`, `uppercase-eyebrow`, `emoji-as-icon`, `outline-none-no-focus`, `button-arrow`, `middledot-chain`, `card-side-stripe` 경고는 수정한다.
- 의도된 예외는 `.vibe-core-41/policy.json`의 `design_lint.ignore_rules` / `design_lint.ignore_paths`에 등록해 관리한다.
