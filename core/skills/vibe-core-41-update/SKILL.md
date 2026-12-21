---
name: vibe-core-41-update
description: >-
  타깃 프로젝트에서 사용자가 "vibe-core-41 최신으로 갱신해 줘", "vibe-core-41 업데이트해 줘" 등
  중앙 하네스 업데이트를 요청할 때 vibe_core_41_update.py로 안전하게 점검·적용·검증하는 스킬.
---

# vibe-core-41-update

타깃 프로젝트에 설치된 중앙 하네스(`vibe-core-41`)를 원격 Git 저장소 기준으로 갱신할 때 아래 순서를 그대로 따른다.

## 1. 실행 스크립트 선택

1. `.agents/tools/vibe_core_41_update.py`가 있으면 우선 사용한다.
2. 없으면 `.harness/core/tools/vibe_core_41_update.py`(또는 `.agents/` 기준 `../.harness/core/tools/vibe_core_41_update.py`)를 사용한다.
3. OS에 따라 Windows는 `python`, macOS/Linux는 `python3`를 사용한다.

## 2. 표준 갱신 순서

```bash
# 1) 변경 예정 내역 미리보기
python .agents/tools/vibe_core_41_update.py --project . --dry-run

# 2) 소유권 충돌 등 이상이 없으면 실제 적용
python .agents/tools/vibe_core_41_update.py --project . --apply

# 3) 최신 상태 검증 (exit 0 확인)
python .agents/tools/vibe_core_41_update.py --project . --check
```

- 특정 브랜치·태그·커밋으로 고정하려면 `--ref <브랜치|태그|커밋>`을 함께 전달한다.
- macOS/Linux에서는 `python` 대신 `python3`를 사용한다.

## 3. 보고 및 안전 규칙

- 이전 버전/커밋 → 새 버전/커밋과 `CREATE`/`UPDATE`/`DELETE`된 파일 목록을 요약해 보고한다.
- 사용자 지시 없이 `git commit`이나 `git push`를 실행하지 않는다.
- 비공개 저장소 인증 오류로 실패하면 임의로 우회하지 말고 Git 인증 상태 및 클라우드 환경의 `iruka41/vibe-core-41` 읽기 권한 필요 안내를 그대로 전달한다.
