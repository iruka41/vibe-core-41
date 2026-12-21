# Changelog

## [0.1.2] - 2026-12-22

- Python 3.9 호환성 수정: 테스트 코드의 Python 3.10+ 전용 `Path.write_text(..., newline=...)` 호출을 `Path.open("w", encoding=..., newline="\n")`으로 교체하고 전체 `.py` 파일의 Python 3.9 문법·표준 라이브러리 호환성 점검 완료

## [0.1.1] - 2026-12-22

- 폴리글롯 훅 래퍼(`core/hooks/run-hook.cmd`) 도입으로 Windows/macOS `hooks.json` 핑퐁 제거 및 OS 무관 명령 생성
- `.gitattributes` 추가로 `*.cmd`·`*.sh` LF 줄바꿈 고정 및 POSIX 복사 시 실행 권한(`0o755`) 부여
- GitHub Actions CI에 `macos-latest` Python `3.9` 호환성 및 OS 셸 기반 `run-hook.cmd` 실실행 테스트 반영

## [0.1.0] - 2026-12-21

- 중앙 하네스 동기화(`adapters/sync.py` copy 모드·소유권 보호) 및 듀얼 프로토콜 가드 훅(`core/hooks/guard_engine.py`)
- 정적 코드 지도·영향 분석·3모드 오프라인 HTML 뷰어(`core/tools/code_map.py`, `code-map` 스킬)
- 범용 안티-AI-슬롭 디자인 가드레일(`10-anti-ai-slop.md`, `core/tools/design_lint.py`, `design-lint` 스킬)
- GitHub 원격 Pull 도입·갱신 및 `--ref` 버전 지정(`core/tools/vibe_core_update.py`, `vibe-core-update` 스킬)
- Windows·macOS·Linux 3개 OS GitHub Actions 자동 테스트(`.github/workflows/tests.yml`)
