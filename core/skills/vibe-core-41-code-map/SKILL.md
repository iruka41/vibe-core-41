---
name: vibe-core-41-code-map
description: >-
  프로젝트 코드 구조 파악, 아키텍처 시각화, 리팩토링 전 영향 범위 분석이 필요할 때
  code_map.py로 CODE_MAP.md, code-map.html, 역의존(--impact) 결과를 생성·조회하는 스킬.
---

# vibe-core-41-code-map

사용자가 코드 구조 요약, 모듈 간 의존성 시각화, 또는 수정 전 영향 범위 분석을 요청하면 아래 순서로 실행한다.

## 1. 실행 스크립트 선택

1. `.agents/tools/code_map.py`가 있으면 우선 사용한다.
2. 없으면 서브모듈 경로인 `.harness/core/tools/code_map.py`(또는 `.agents/` 기준 `../.harness/core/tools/code_map.py`)를 사용한다.
3. OS에 따라 Windows는 `python`, macOS/Linux는 `python3`를 사용한다.

## 2. 실행 명령

### 전체 코드 지도 생성 (`code-map.json`, `CODE_MAP.md`, `code-map.html`)

```bash
# Windows (copy 모드 우선)
python .agents/tools/code_map.py --project .

# Windows (relative 서브모듈 모드)
python .harness/core/tools/code_map.py --project .

# macOS / Linux (python 대신 python3 사용)
python3 .agents/tools/code_map.py --project .
```

- 줄 수 경고 기준을 바꾸려면 `--max-lines <정수>`(기본 `700`)를 붙인다.
- 출력 디렉터리를 바꾸려면 `--out-dir <경로>`(기본 `.vibe-core-41/map`)를 붙인다.

### 리팩토링 전 역의존 영향 분석 (`--impact`)

```bash
python .agents/tools/code_map.py --project . --impact <상대경로>
```

- 파일을 생성하지 않고 대상 파일의 **1차 역의존**(직접 참조)과 **2차 역의존**(간접 참조)을 stdout으로 출력한다.

## 3. 응답 근거 원칙

- **구조·아키텍처 질문**: 생성된 `.vibe-core-41/map/CODE_MAP.md`의 통계, 경고(`700줄 초과`, `순환 의존`), 폴더별 심볼·의존성을 근거로 답한다.
- **시각화 요청**: `.vibe-core-41/map/code-map.html` 경로를 안내해 브라우저에서 열 수 있도록 한다(외부 CDN 없이 단독 실행).
- **리팩토링 영향 범위 질문**: `--impact <상대경로>`의 1차/2차 영향 파일 목록과 해당 파일의 초과 줄 수·순환 의존 여부를 근거로 보고한다.
