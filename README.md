# vibe-core-41

`vibe-core-41` 중앙 하네스입니다. 외부 패키지 없이 Python 표준 라이브러리만으로 Windows(`python`)와 macOS/Linux(`python3`)에서 동작합니다.

## 다른 프로젝트에 최초 도입하기 (에이전트용)

아직 `vibe-core-41`이 없는 프로젝트(로컬 또는 클라우드)에서 사용자가 `https://github.com/iruka41/vibe-core-41` 주소를 주며 "도입해 줘"라고 요청하면 아래 3단계 표준 절차를 순서대로 실행합니다.

1. **임시 클론 및 매니페스트 준비**: 임시 폴더에 저장소를 얕게 클론합니다.
   ```bash
   git clone --depth 1 https://github.com/iruka41/vibe-core-41.git <임시폴더>
   ```
   대상 프로젝트에 `.vibe-core-41/manifest.json`이 없으면 아래 최소 내용으로 생성합니다(`hook_mode: "copy"`, `source_repo` 포함).
   ```json
   {
     "schema_version": 1,
     "project_name": "<프로젝트명>",
     "harness_dir": ".harness",
     "hook_mode": "copy",
     "source_repo": "https://github.com/iruka41/vibe-core-41.git",
     "rules": { "core": ["*"], "project": [".vibe-core-41/rules/*.md"] },
     "skills": { "core": ["*"] },
     "hooks": { "enabled": true }
   }
   ```
2. **동기화 적용**: 임시 폴더의 `adapters/sync.py`를 대상 프로젝트에 실행합니다(Windows: `python`, macOS/Linux: `python3`).
   ```bash
   python <임시폴더>/adapters/sync.py --project . --hook-mode copy --apply
   ```
3. **임시 폴더 삭제 및 검증**: 임시 폴더를 삭제한 뒤, 프로젝트 내부에 복사된 갱신 도구로 메타데이터 기록 및 `--check` 통과를 확인합니다.
   ```bash
   python .agents/tools/vibe_core_41_update.py --project . --apply
   python .agents/tools/vibe_core_41_update.py --project . --check
   ```

> 원격 저장소 접근 안내: 기본 저장소 `iruka41/vibe-core-41`은 공개 저장소이므로 별도 인증 없이 클론·갱신할 수 있습니다. 접근 오류 시 네트워크 상태와 저장소 URL·브랜치/태그를 확인해야 하며 비공개 포크를 사용하는 경우에만 Git 인증(자격 증명 관리자/SSH/토큰)이 필요합니다.

## 디렉터리 구조

```text
vibe-core-41/
├── .gitattributes                  # *.cmd, *.sh LF 줄바꿈 고정
├── CHANGELOG.md
├── README.md
├── VERSION                         # 0.4.3
├── core/
│   ├── rules/
│   │   ├── 05-global-principles.md # OS 중립 전역 핵심 운영 원칙 5항목
│   │   └── 10-anti-ai-slop.md      # 범용 안티-AI-슬롭 디자인 가드레일 규칙
│   ├── skills/
│   │   ├── vibe-core-41-code-map/
│   │   │   └── SKILL.md            # 코드 지도·시각화·역의존 영향 분석 안내 스킬
│   │   ├── vibe-core-41-design-lint/
│   │   │   └── SKILL.md            # UI 작성·수정 후 design_lint.py 점검 안내 스킬
│   │   └── vibe-core-41-update/
│   │       └── SKILL.md            # 원격 하네스 갱신(--dry-run/--apply/--check) 안내 스킬
│   ├── hooks/
│   │   ├── guard_engine.py         # PreToolUse / beforeShellExecution 표준 가드 훅 (Antigravity·Grok Build·포터블)
│   │   ├── post_check.py           # PostToolUse 최소 비용 자동 점검 훅 (문법·줄 수·비밀키 마스킹)
│   │   └── run-hook.cmd            # Windows(cmd)·macOS/Linux(sh) 공용 폴리글롯 훅 래퍼
│   └── tools/
│       ├── code_map.py             # 표준 라이브러리 코드 지도·영향 분석·시각화 CLI
│       ├── design_lint.py          # 표준 라이브러리 안티-AI-슬롭 정적 점검 CLI
│       └── vibe_core_41_update.py  # 원격 Git Pull 기반 하네스 갱신 CLI
├── adapters/
│   └── sync.py                     # 규칙·스킬·훅·도구 동기화 CLI (--dry-run / --apply / --check)
└── tests/
    ├── test_code_map.py            # unittest: 파싱·초과 줄·순환 의존·역추적·HTML/MD 생성 검증
    ├── test_design_lint.py         # unittest: 11개 규칙 탐지·오탐 방지·baseline·--changed 검증
    ├── test_guard_engine.py        # unittest: 가드 엔진 규칙·정책 결합·포터블 호환·fail-open 검증
    ├── test_naming_consistency.py  # unittest: 저장소 전역 옛 식별자 0건 및 명칭 통일 검증
    ├── test_post_check.py          # unittest: PostToolUse 문법·줄 수·비밀키 마스킹·오탐 방지·하네스 분기 검증
    ├── test_sync.py                # unittest: sync.py 모드·소유권·OS 무관 hooks.json 검증
    └── test_vibe_core_41_update.py # unittest: 원격 갱신·태그/커밋·메타데이터 보존·에러 처리 검증
```

## 대상 프로젝트 설정 예시

### `.vibe-core-41/manifest.json` (필수)

```json
{
  "schema_version": 1,
  "project_name": "test-project",
  "harness_dir": ".harness",
  "hook_mode": "relative",
  "rules": {
    "core": ["*"],
    "project": [".vibe-core-41/rules/*.md"]
  },
  "skills": {
    "core": ["*"]
  },
  "hooks": {
    "enabled": true
  }
}
```

- `hook_mode`:
  - `"relative"`(기본): `.agents/` 기준으로 `"../<harness_dir>/core/hooks/run-hook.cmd"`를 통해 `guard_engine.py`와 `post_check.py`를 호출합니다(`.cursor/hooks.json`에서는 큰따옴표 없는 프로젝트 루트 기준 상대경로 `<harness_dir>/core/hooks/...` 사용).
  - `"copy"`: 서브모듈이 없는 환경을 위해 `.agents/hooks/guard_engine.py`, `.agents/hooks/post_check.py`, `.agents/hooks/run-hook.cmd`와 `core/tools/*.py`(`code_map.py`, `design_lint.py`, `vibe_core_41_update.py`)를 복사하고 `.agents/hooks.json`은 `"./hooks/run-hook.cmd" ./hooks/guard_engine.py`·`./hooks/post_check.py`를 호출합니다.

### `.vibe-core-41/policy.json` (선택)

`guard_engine.py`가 기본 내장 규칙(`.vibe-core-41-protected.txt` 쓰기 `deny`, 정밀 Git/셸 안전 가드: `git push`(Antigravity 전면 `deny`, `grok-build`는 비보호 작업 브랜치의 명시적 일반 푸시만 허용)·`commit --amend`·보호 브랜치 `commit`/삭제·`reset --hard` `deny`, 작업 브랜치 `commit`·`reset`·`restore`·`clean`·강제 `checkout`·`merge` `force_ask`)에 동적으로 결합합니다.

```json
{
  "protected_paths": ["secrets/*.env"],
  "deny_commands": ["rm -rf /"],
  "force_ask_commands": ["deploy prod"],
  "ask_commands": ["npm publish"],
  "design_lint": {
    "ignore_rules": ["button-arrow"],
    "ignore_paths": ["legacy/**"]
  },
  "post_check": {
    "enabled": true,
    "max_lines": 700
  }
}
```

- `post_check`: `post_check.py`의 선택 설정입니다. `enabled`를 `false`로 두면 자동 점검을 즉시 스킵하고, `max_lines`는 코드 파일 줄 수 경고 기준(양의 정수, 기본값 `700`)을 덮어씁니다.

## `guard_engine.py` 호환 프로토콜 (`native` / `portable` / `grok-build`)

`core/hooks/guard_engine.py`는 내장 규칙과 `.vibe-core-41/policy.json` 판단 로직을 공통으로 쓰며 CLI 옵션(`--harness`, `--event`)과 `stdin` JSON 구조로 프로토콜을 판별합니다.

- **감지 기준**: `--harness grok-build`이거나 `hook_event_name`이 `beforeShellExecution`/`preToolUse`이면 `grok-build`(`.cursor/hooks.json`), 그 외 `hook_event_name` 키가 있으면 `portable`(Agent Plugins 1.1), 없으면 `native`(Antigravity) 모드로 동작합니다.
- **입력 해석**: `before_shell_execution` 이벤트(또는 도구 정보 없는 최상위 `command`)는 `command`를 직접 검사합니다. 그 외에는 `tool_profile` 객체를 우선 해석하며(`file.modify`: `input.operations`의 `path`/`from`/`to` 전체 검사, `shell`: `input.command` 검사, 그 외 프로필은 통과) 없으면 `toolCall`/`tool_name` + `args`/`tool_input` 경로로 폴백합니다. 워크스페이스 경로는 `workspacePaths`·`workspace_paths`·`workspace_roots`·`cwd`·`CURSOR_PROJECT_DIR` 순으로 탐색합니다.
- **`git push` 분기 정책**: `native`/`portable`(Antigravity)은 모든 `git push`를 전면 `deny`합니다. `grok-build`(클라우드)는 비보호 작업 브랜치에 대한 명시적 일반 `git push`(예: `git push -u origin <branch>`)만 허용하며 빈 refspec·강제(`--force`/`-f`/`--force-with-lease`/`--force-if-includes`/`+`)·삭제(`--delete`/`-d`/`:branch`/`branch:`)·대량/우회(`--all`/`--mirror`/`--branches`/`--tags`/`--prune`/`--no-verify`)·동적/와일드카드 인자·detached HEAD·보호 브랜치(`main`/`master`/`origin/HEAD`, 대소문자 무시)·비브랜치 ref(`refs/tags/...` 등) 푸시는 `deny`합니다.
- **출력 규격**:
  - `native`: `{"decision": "allow"|"deny"|"ask"|"force_ask", "reason": "..."}` 1줄 JSON 출력(예외·깨진 JSON fail-open 포함, `exit 0`).
  - `portable`: `allow`와 예외·깨진 JSON fail-open(`stderr` 경고 기록)은 완전 빈 `stdout` + `exit 0`, `deny`는 1줄 JSON 출력, `force_ask`/`ask`는 `{"decision": "deny", "reason": "[Portable mode: confirmation required] <기존 사유>"}`로 변환합니다.
  - `grok-build`: `allow`와 예외·깨진 JSON fail-open은 `{"permission": "allow"}`, `deny`는 `{"permission": "deny", "user_message": "...", "agent_message": "..."}`, `force_ask`/`ask`는 `before_shell_execution`에서 `permission: "ask"`, `pre_tool_use`에서 `permission: "deny"`(`[Grok Build preToolUse: confirmation required] ` 접두어)로 출력합니다.

## `post_check.py` 자동 점검 훅 (PostToolUse)

`core/hooks/post_check.py`는 파일 수정 직후 방금 수정한 단일 파일만 외부 의존성 없이 Python 3.9+ 표준 라이브러리(`-S` 안전)로 점검합니다.

- **CLI 옵션**: `--harness` (`auto` | `antigravity` | `grok-build` | `portable`, 기본값 `auto`). `auto`일 때 `stdin` JSON에 `hook_event_name` 키가 있으면 `portable`, 없으면 `antigravity`로 판별합니다.
- **초고속 안전 스킵(항상 `exit 0`, 예외 시 fail-open)**: 빈/깨진 JSON 또는 객체가 아닌 입력, 비어 있지 않은 `error` 문자열, 미존재·비일반 파일, `1MiB` 초과, 앞 `8KB`에 `\x00`이 포함된 바이너리, 바이너리·lock·`.min.js`/`.min.css` 파일, `policy.json`의 `post_check.enabled: false` 조건에서 즉시 스킵합니다.
- **3종 자동 점검**:
  1. **문법 깨짐 감지**: `.py`는 `ast.parse`(`.pyc` 미생성), `.json`은 `json.loads`(`utf-8-sig` BOM 지원)로 검사합니다.
  2. **줄 수 초과 경고**: 코드 파일 확장자 19종에서 줄 수가 `post_check.max_lines`(기본 `700`)를 넘으면 현재 줄 수와 기준을 알립니다.
  3. **고신뢰 비밀키·토큰 감지**: AWS, GitHub, Slack, Google API, OpenAI, Anthropic, Stripe Live, HuggingFace, Private Key 헤더 9종을 선필터 후 정규식으로 탐지합니다. 테스트/예시 경로·`.env.example`/`.env.sample`/`.env.template`·플레이스홀더·환경변수/템플릿 참조(`${`, `$`, `%`, `{{`, `<`)·끝 20자 고유 문자 6개 미만(Private Key 헤더 제외)은 제외하며, 경고에는 원문 대신 앞 4~5자 + `***` 마스킹과 줄 번호·유형명만 출력합니다.
- **출력 형식**:
  - `antigravity`: 경고 시 `{"overwriteResult": ...}`(기존 비어 있지 않은 `result` 보존 후 하단에 추가), 경고 없음/fail-open 시 `{}`.
  - `grok-build`: 경고 시 `{"additional_context": ...}`, 경고 없음/fail-open 시 `{}`.
  - `portable`: 경고 시 `{"additional_context": ...}`, 경고 없음/fail-open 시 완전 빈 `stdout`.
- **`adapters/sync.py` 연동**: `.agents/hooks.json`의 `PostToolUse`와 `.cursor/hooks.json`의 `postToolUse`에 `timeout: 5`로 등록됩니다. `.cursor/hooks.json`은 기존 사용자 `postToolUse` 훅을 보존한 채 `post_check.py` + `--harness grok-build` 관리 항목만 갱신하며 `hooks.enabled: false` 시 관리 항목만 제거합니다.

## `code_map.py` 코드 지도·영향 분석

`core/tools/code_map.py`는 외부 패키지 없이 Python 표준 라이브러리만으로 `.py`, `.js`, `.jsx`, `.ts`, `.tsx`, `.mjs` 파일의 구조·의존성을 분석합니다. `vibe-core-41-code-map` 스킬(`core/skills/vibe-core-41-code-map/SKILL.md`)은 `.agents/tools/code_map.py`를 우선 사용하고, 없으면 `../.harness/core/tools/code_map.py`(또는 `.harness/core/tools/code_map.py`)를 실행해 결과를 근거로 답합니다.

```bash
# 전체 코드 지도 생성 (.vibe-core-41/map/code-map.json, CODE_MAP.md, code-map.html)
python core/tools/code_map.py --project . --out-dir .vibe-core-41/map --max-lines 700

# 리팩토링 전 1차/2차 역의존 영향 분석 (파일 미생성)
python core/tools/code_map.py --project . --impact path/to/file.py
```

- **진단**: `--max-lines`(기본 `700`) 초과 파일 목록과 3색 DFS 기반 순환 의존(`cycles`)을 탐지합니다.
- **산출물**(UTF-8 무BOM + LF): `code-map.json`(전체 노드·간선·경고), `CODE_MAP.md`(통계·경고·Mermaid `flowchart LR`·폴더별 요약), `code-map.html`(외부 CDN 없는 단일 자급자족 SVG 시각화, 검색·필터·우측 상세 패널).
- macOS/Linux에서는 `python` 대신 `python3`를 사용합니다.

## `design_lint.py` 안티-AI-슬롭 가드레일

특정 테마·색상·`DESIGN.md`에 종속되지 않는 범용 가드레일입니다. `core/rules/10-anti-ai-slop.md`는 항상 프로젝트 기존 디자인 토큰·문서와 사용자 요청을 최우선으로 따르며, `core/tools/design_lint.py`는 외부 패키지·Node 의존성 없이 `python -S`와 UTF-8 BOM(`utf-8-sig`) 환경에서 동작합니다. `vibe-core-41-design-lint` 스킬(`core/skills/vibe-core-41-design-lint/SKILL.md`)은 UI 작성·수정 직후 점검 명령 실행을 안내합니다.

```bash
# 변경된 UI 파일만 점검 (기본 경고 전용, exit 0)
python core/tools/design_lint.py --project . --changed

# 전체 점검 / JSON 출력 / 엄격 모드(경고 시 exit 1)
python core/tools/design_lint.py --project .
python core/tools/design_lint.py --project . --changed --json
python core/tools/design_lint.py --project . --changed --strict

# 기준선 저장 및 신규 경고만 보고
python core/tools/design_lint.py --project . --write-baseline .vibe-core-41/design-lint-baseline.json
python core/tools/design_lint.py --project . --baseline .vibe-core-41/design-lint-baseline.json
```

- **대상 확장자**: `.html`, `.css`, `.scss`, `.jsx`, `.tsx`, `.vue`, `.svelte` (무시 폴더 제외).
- **탐지 규칙 (11종)**: `transition-all`, `gradient-text`, `purple-gradient`, `neon-glow`, `decorative-radial`, `uppercase-eyebrow`, `emoji-as-icon`, `outline-none-no-focus`, `button-arrow`, `middledot-chain`, `card-side-stripe`.
- 프로젝트별 예외는 `.vibe-core-41/policy.json`의 선택적 `design_lint`(`ignore_rules`, `ignore_paths`)로 지정합니다.

## `adapters/sync.py` 사용법

Windows에서는 `python`, macOS/Linux에서는 `python3`를 사용합니다.

```bash
# 변경 예정 항목 미리보기 (기본 모드, 파일 미수정)
python adapters/sync.py --project /path/to/project --dry-run

# 실제 적용 및 .vibe-core-41/.managed-files.json 기록
python adapters/sync.py --project /path/to/project --apply

# 드리프트 검사 (최신이면 exit 0, 변경/잔여 관리 파일 있으면 exit 1)
python adapters/sync.py --project /path/to/project --check

# 서브모듈 없는 환경용 훅 복사 모드
python adapters/sync.py --project /path/to/project --apply --hook-mode copy
```

- `AGENTS.md`는 마커(`<!-- vibe-core-41:core-rules:start/end -->`, `<!-- vibe-core-41:project-rules:start/end -->`)로 중앙 영역과 프로젝트 영역을 구분합니다.
- `.vibe-core-41/.managed-files.json`에 기록된 파일만 관리·정리하며 기존 프로젝트 스킬과 커스텀 `hooks.json` 키는 건드리지 않습니다.
- 비관리 기존 파일이 중앙 스킬·훅·도구 복사 경로(`.agents/skills/`, `.agents/hooks/`, `.agents/tools/`)와 충돌하면 덮어쓰지 않고 종료 코드 `2`로 중단합니다.
- OS에 관계없이 폴리글롯 래퍼(`run-hook.cmd`)를 호출하는 동일한 `.agents/hooks.json`을 생성합니다. (`--os` 옵션은 CLI 하위 호환용으로 유지되며 POSIX `copy` 모드에서는 `.agents/hooks/run-hook.cmd`에 실행 권한 `0o755`를 자동 부여합니다.)

## OS 전환 시 운영 규칙

- `v0.1.1`부터 `.agents/hooks.json`은 OS 무관 폴리글롯 래퍼(`run-hook.cmd`)를 호출하므로 Windows와 macOS/Linux 간 전환 시 `sync.py --apply`를 다시 실행하거나 `hooks.json`을 수정할 필요가 없습니다.
- Windows(`cmd /c`)는 `py -3` → `python` → `python3`, macOS/Linux(`sh -c`)는 `python3` → `python` 순으로 Python 3을 자동 탐색해 `PYTHONUTF8=1`·`-S`로 실행합니다.
- `.gitattributes`가 `*.cmd`·`*.sh`를 LF로 고정하며, POSIX 환경의 `copy` 모드는 `sync.py --apply` 시 `0o755` 권한을 부여하고 `relative` 모드는 Git에 `100755`로 기록된 `core/hooks/run-hook.cmd`를 직접 실행합니다.
- **안티그래비티 클라우드(DevBox) 참고**: `AGENTS.md`·스킬·CLI 도구·원격 갱신(`--check`)은 정상 동작하지만, 현재 안티그래비티 클라우드(DevBox) 런타임은 `.agents/hooks.json`(`PreToolUse`/`PostToolUse`) 자동 실행을 지원하지 않으므로 클라우드 세션에서는 훅 자동 차단이 동작하지 않습니다(로컬 Windows/macOS 안티그래비티 및 그록 빌드 클라우드에서는 정상 동작).

## 자체 테스트

```bash
# Windows
python -m unittest discover -s tests -v

# macOS / Linux
python3 -m unittest discover -s tests -v
```

## 다음 단계: 테스트 프로젝트 4가지 실증 확인

임시 테스트 프로젝트에 `.vibe-core-41/manifest.json`을 준비하고 `sync.py --apply`를 실행한 뒤 아래 4가지를 확인합니다.

1. **중앙 규칙 병합 (`05-global-principles.md`)**: 생성된 `AGENTS.md`의 `core-rules` 영역에 `05-global-principles.md`(`전역 핵심 운영 원칙`)와 `10-anti-ai-slop.md`가 순서대로 병합되었는지 확인합니다.
2. **중앙 스킬 배포 (`vibe-core-41-update` 등)**: `.agents/skills/`에 `vibe-core-41-code-map`, `vibe-core-41-design-lint`, `vibe-core-41-update` 3종이 배치되고 `"vibe-core-41 업데이트해 줘"` 같은 요청에 `vibe-core-41-update` 스킬 절차(`--dry-run` → `--apply` → `--check`)로 응답하는지 확인합니다.
3. **`PreToolUse` 가드 (`guard_engine.py`)**: `.vibe-core-41-protected.txt` 수정 및 `git push` 실행 시 차단(`deny`), `git clean` / `git merge` 실행 시 강제 확인 프롬프트(`force_ask`)가 동작하는지 확인합니다.
4. **`PostToolUse` 자동 점검 (`post_check.py`)**: 문법 오류가 있는 `.py`/`.json` 파일 저장이나 `max_lines` 초과 파일 수정 직후 `PostToolUse` 경고가 반환되는지 확인합니다.
