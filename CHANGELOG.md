# Changelog

## [0.4.3] - 2026-12-23

- `core/hooks/guard_engine.py`의 `evaluate_tool_call(..., protocol="native")`·`_GitGuardEvaluator(..., allow_cloud_branch_push=False)`·`_eval_push` 추가: Antigravity(`native`/`portable`)에서는 모든 `git push`를 기존대로 전면 차단하고 그록 빌드(`grok-build`)에서만 비보호 작업 브랜치의 명시적 일반 `git push`를 허용하며 강제·삭제·대량/우회 옵션·동적/와일드카드 인자·빈 refspec·detached HEAD·보호 브랜치(`main`/`master`/`origin/HEAD`, 대소문자 무시)·비브랜치 ref 푸시를 차단
- `tests/test_guard_engine.py`에 Antigravity(`native`/`portable`) 차단 유지 및 그록 빌드(`grok-build`) 작업 브랜치 `git push` 허용·차단 단위 테스트 추가

## [0.4.2] - 2026-12-23

- 저장소 공개(Public) 전환에 맞춰 `README.md` 제목·소개·원격 저장소 접근 안내 및 디렉터리 버전 표기(`0.4.2`) 정리
- `core/tools/vibe_core_41_update.py`의 `_format_git_failure` 원격 접근 안내 문구와 `core/skills/vibe-core-41-update/SKILL.md` 오류 대응 규칙을 공개 저장소 기준으로 갱신

## [0.4.1] - 2026-12-22

- `README.md` 최초 도입 안내의 `adapters/sync.py --target .` 표기를 `--project .`으로 수정하고 하단 실증 확인 기준을 실제 중앙 규칙(`05-global-principles.md`)·스킬(`vibe-core-41-update` 등)·`PreToolUse`/`PostToolUse` 훅 기준으로 갱신
- 초기 검증용 카나리 규칙(`core/rules/00-canary.md`) 및 카나리 스킬(`core/skills/vibe-core-41-ping/`) 제거
- `tests/test_naming_consistency.py`, `tests/test_sync.py`, `tests/test_vibe_core_41_update.py`의 카나리 참조를 실제 중앙 규칙·스킬(`05-global-principles.md`, `vibe-core-41-update`) 기준으로 갱신

## [0.4.0] - 2026-12-22

- 최소 비용 PostToolUse 자동 점검 훅 `core/hooks/post_check.py`(순수 Python 3.9+ stdlib, `-S` 안전, fail-open) 추가: `.py`(`ast.parse`)·`.json`(`json.loads`) 문법 오류 감지, 코드 파일 줄 수 제한 경고(기본 `700`, `.vibe-core-41/policy.json`의 `post_check.enabled`·`post_check.max_lines` 지원), 고신뢰 비밀키·토큰 9종 탐지(오탐 필터·원문 마스킹), Antigravity(`overwriteResult`)·Grok Build/Portable(`additional_context`) 하네스별 출력 분기
- `adapters/sync.py` 연동: `.agents/hooks.json`의 `PostToolUse`와 `.cursor/hooks.json`의 `postToolUse` 생성·병합(`timeout: 5`), `copy` 모드 `.agents/hooks/post_check.py` 복사 및 `.vibe-core-41/.managed-files.json` 추적, 기존 사용자 `postToolUse` 훅 보존 및 `hooks.enabled: false` 시 관리 항목만 제거
- `tests/test_post_check.py` 신규 작성 및 `tests/test_sync.py` PostToolUse/postToolUse·병합·제거·0 drift 검증 추가

## [0.3.1] - 2026-12-22

- `core/hooks/guard_engine.py`에 그록 빌드(`.cursor/hooks.json`) 어댑터 추가: `--harness`/`--event` CLI 옵션, `write`/`edit`/`strreplace`/`delete` 및 `shell`/`bash` 도구명 인식 확장, `workspace_roots`/`CURSOR_PROJECT_DIR`/최상위 `command` 파싱 보강, `permission` 출력 직렬화(`preToolUse` 확인 필요 시 `deny` 전환, `beforeShellExecution`은 `ask`, 예외 시 `allow` fail-open)
- `adapters/sync.py`에 `.cursor/hooks.json` 생성·병합 추가: Windows PowerShell/POSIX `sh` 공용 무따옴표 `command` 생성, 기존 사용자 훅 및 타 이벤트 보존, `hooks.enabled: false` 시 관리 항목만 제거, `stale_deletes` 제외 및 `.vibe-core-41/.managed-files.json` 추적
- `tests/test_guard_engine.py` 및 `tests/test_sync.py`에 그록 빌드 훅 판정, 크로스플랫폼 `run-hook.cmd` 래퍼 실행, `.cursor/hooks.json` 병합·제거·0 drift 테스트 추가

## [0.3.0] - 2026-12-22

- 초경량 OS 중립 핵심 규칙 `core/rules/05-global-principles.md` 추가(`00-canary.md`와 `10-anti-ai-slop.md` 사이 자동 병합)
- `core/hooks/guard_engine.py`에 토큰 파서 기반 정밀 Git/셸 안전 가드 통합(`push`/`commit --amend`/보호 브랜치 `commit`·삭제/`reset --hard` `deny`, 작업 브랜치 `commit`·`reset`·`restore`·`clean`·강제 `checkout`·`merge` `force_ask`, 붙은 연산자·Windows 역슬래시·중첩 셸·문자열/주석·동적 경로 파싱 함정 5종 방어)
- `tests/test_guard_engine.py` 실저장소·파싱 함정 검증 테스트 대폭 확충 및 `tests/test_sync.py` 핵심 규칙 병합 순서 검증 추가

## [0.2.0] - 2026-12-22

- **Breaking Change**: 메타 폴더 `.vibe-core/` → `.vibe-core-41/`(`manifest.json`, `.managed-files.json`, `policy.json`, `rules/*.md`, `map/`, `design-lint-baseline.json`) 및 매니페스트 버전 키 `vibe_core_version` → `vibe_core_41_version` 전면 통일
- 내부 스킬 4종(`vibe-core-41-code-map`, `vibe-core-41-design-lint`, `vibe-core-41-ping`, `vibe-core-41-update`), 원격 갱신 도구(`core/tools/vibe_core_41_update.py`), 테스트(`tests/test_vibe_core_41_update.py`) 명칭 통일
- 훅 키(`vibe-core-41-guard`), 관리 마커(`<!-- vibe-core-41:... -->`), 내장 보호파일(`.vibe-core-41-protected.txt`), 로그 접두어·임시폴더·카나리 호출어(`"vibe-core-41 확인"`) 통일 및 잔존 옛 식별자 자동 감사 테스트(`tests/test_naming_consistency.py`) 추가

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
