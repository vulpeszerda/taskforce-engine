# tf (taskforce) — 범용 자가개선 멀티에이전트 라이브러리

사람이 목표를 주면 모듈(블랙박스 프로그램)들이 티켓으로 일을 나눠 처리하고, 스스로 운영 방식과 지식을 개선하는 시스템을
만드는 **라이브러리**다. 모듈 안에서 claude·스크립트 등 무엇을 쓰든 관여하지 않고 **인터페이스(`taskforce/1`)만** 정한다.
같은 구조가 모듈 안에서 재귀적으로 반복된다.

## tf와 인스턴스
| 이름 | 무엇 | 어디 |
|---|---|---|
| **tf** (이 레포) | 라이브러리 — 엔진·인터페이스·SDK·코어 모듈 팩·설계 문서 | GitHub `vulpeszerda/taskforce-engine` |
| **tftf** | tf를 개선하기 위한 tf 인스턴스(상시 실행). tf issue를 5분마다 감시해 DV가 PR·자동 머지까지 한다(T-0101) | `~/workspace/tftf` — 운영 문서는 그쪽 `CLAUDE.md`·`docs/STATUS.md` |
| 다른 인스턴스 | tf로 띄우는 업무별 인스턴스(예: biz-wiz, 아직 안 띄움) | 각자 디렉터리 |

인스턴스는 이 레포를 클론하지 않고 자기 venv에 **pip로 설치**해 쓴다(README "설치", issue #29). 고치는 작업본(클론·브랜치)은 실행에 섞이지 않게 따로 둔다.

## 레포 지도
```
taskforce/        # 엔진(core·store·runner·server·bridge·cron·humanboard·dashboard) · CLI(taskforce, tf) · sdk/(claude 모듈 템플릿)
  packs/          #   코어 6모듈(Leader·AU·AR·DV·ST·LN)과 선택 검수 모듈(RV)의 기본 틀 — 패키지 데이터. taskforce install <project> <이름>으로 인스턴스 홈에 복사
tests/            # PYTHONPATH=.:tests python3 -m unittest discover -s tests
docs/             # 설계 기준 문서
  INTERFACE.md    #   D6 모듈 인터페이스 taskforce/1 — 설계의 중심
  MODULES.md      #   D3 코어 모듈 명세
  ENGINE.md       #   D5 엔진 설계
  DATA.md         #   D4 데이터 계약
  OPERATIONS.md   #   D2·D7~D12 운영 설계
  STAGE1.md       #   1단계 목표·완료 기준(6절)·구현 단계(7-1)·결정 목록(8절)
  decisions/      #   설계 단계 결정 티켓 T-0001~ (기록 보존용)
  audits/ html/   #   설계 감사 · 공유용 HTML
  history/        #   옛 계획·시제품 CLI(prototype-harness)·설계 전이 로그
```

## 일하는 법
- **변경은 issue → 브랜치 → 테스트 통과 → PR(`Closes #N`) → squash 머지.** main에 직접 커밋하지 않는다. 커밋 메시지 끝에 `Co-Authored-By` 줄.
- **글쓰기**: issue·PR·문서는 배경을 모르는 IT 고등학생도 이해하게 쓴다 — 첫 줄 요약, 배경 먼저, ID·약어 풀어 쓰기,
  복잡하면 mermaid 다이어그램·표(tftf 층 규칙 1절과 같다).
- **설계를 바꾸는 결정**은 사람이 한다. 정해지면 `docs/STAGE1.md` 8절 표에 한 줄 남기고 관련 문서를 고친다(근거 issue·PR 링크).
  `docs/decisions/`는 설계 단계 기록이라 새로 쓰지 않는다.
- 엔진은 판단하지 않는다(T-0069) — 판단(LLM)은 전부 모듈 몫. 엔진은 인터페이스를 기계적으로 집행한다.
- 비밀 값(토큰·키)은 레포·티켓·로그 어디에도 쓰지 않는다.
- 사람에게 보여줄 문서는 단일 HTML(외부 의존 없음, 그림은 SVG)로 만들어 `share-file`로 공유하고, 이전 링크는 내린다.
