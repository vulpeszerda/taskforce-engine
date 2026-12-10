"""에이전트 모듈 템플릿 — 매니페스트의 command로 쓴다: [python, "-m", "taskforce.sdk.agent_module"]

모듈 루트의 MODULE.md = 플레이북(일하는 절차). R&R·규칙·목표는 엔진이 쌓아서(rules API) 그 앞에 넣는다(issue #54).
선택으로 agent.toml:
  backend = "grok"                                # 에이전트 CLI(issue #236·#237·#320) — claude(기본)·grok·codex·opencode·kimi
  allowed_tools = ["Bash(tf:*)", "Bash(gh issue:*)", "Read", "Write"]   # 기본(tf + 파일 도구)을 대체. claude 밖은 opencode만 옮긴다
  tools = ["Bash", "Read", "Write", "Agent"]      # 보이는 도구(issue #196) — 없으면 allowed_tools의 도구 + Read·Glob·Grep, "default"면 전부. claude만
  model = "sonnet"                                # 위 backend의 모델
  [models]                                        # 받는 종류별 모델(issue #194) — 없는 종류는 위 model(없으면 CLI 기본)
  report = "haiku"
  [backends]                                      # 받는 종류별 backend(issue #320) — 다른 backend인 종류는 위 model 대신 [models] 또는 CLI 기본
  report = "kimi"
  stall = "10m"
  thread_notes_max = 8000                         # 프롬프트에 넣는 내 note 전체 길이 상한(issue #135)
  [gates]                                         # 받는 종류별 사전 확인(issue #120) — 종료 코드 0이면 claude 없이
  upgrade-check = ["tf", "engine-upgrade", "--check"]   # 그 출력으로 done, 아니면 출력을 티켓의 gate로 넘겨 claude가 처리
                                                  # 명령은 TF_TICKET_ID와 표준 입력(티켓 보기 JSON)으로 티켓을 받는다(issue #197)
실행 한 번에 티켓 하나:
  claim(= next + take) → 에이전트에게 티켓과 tf 사용법을 주고 실행 → 에이전트가 tf로 done/drop/send(블로커)를 직접 한다.
  쌓여 있던 알림(fyi)은 claim_fyi로 함께 꺼내 프롬프트 끝에 "함께 온 알림"으로 붙인다(issue #258).
에이전트가 끝내지 못하면 그대로 두고 종료 — 엔진이 내려놓는다(정상 종료) 또는 실패로 센다(비정상).
실행 요약(stdout 마지막 줄)에 사용량을 싣는다(T-0061, DATA 4절).
"""
import json
import os
import subprocess
import sys
import time
import tomllib

from ..client import APIError, Client
from ..writing import WRITING_GUIDE
from . import codex, grok, kimi, opencode, resume
from .claude import SKILLS_DIR, TEMPFAIL_KINDS, AgentResult, run_agent

TEMPFAIL = 75  # EX_TEMPFAIL — 엔진 runner.TEMPFAIL과 같은 값(INTERFACE 7절)

TF_GUIDE = """
## 일하는 법 (taskforce 모듈)
너는 taskforce 플랫폼의 모듈이다. 바깥과 통하는 길은 `tf` 명령뿐이다(Bash로 실행).
- Bash 한 호출에 한 명령: `cd X &&`·`VAR=…`·`;`·`&&`·heredoc이 붙으면 허용된 `tf`·`git`도 막힌다(issue #418).
  다른 폴더는 `git -C X log·show`·절대 경로로, 파일 읽기·찾기는 Read·Grep·Glob으로, 여러 줄 셸과 `python3 -c`(한 줄도 막힘, #458)는 `python3 tools/<이름>.py`로.
  따옴표 안 줄바꿈·큰따옴표 안 `$`·`<`도 막힌다 — 여러 줄 글은 파일에 써서 `--…-file`로,
  `$`는 작은따옴표에, 입력은 파일 경로 인자로(issue #424·#446).
- 긴 출력(`tf observe`·`tf show`·`gh` 등)은 `work/` 파일로 받아 jq·Grep으로 본다 — 먼저 개수, 펼칠 땐 칸을 골라 글을 자른다(대화에 남으면 뒤 턴마다 다시 읽힌다, issue #470). work/ 파일은 7일 뒤 지워지니 남길 것은 notes/에(#498).
- 티켓은 title(한 줄 요약, 80자까지) + body(마크다운 본문) + data(기계가 읽는 JSON, 받는 쪽 스키마로 검사)다.
  사람이 읽을 글은 title·body에, 해시·번호 같은 기계용 값은 data에 쓴다. 받은 티켓의 값도 data에 있다.
  쓰는 법은 맨 아래 "티켓 글쓰기 기준".
- 끝내기: tf done <티켓ID> "<결과 — 첫 줄은 한 문장 요약>" (길면 --result-file <파일>) · 못 하면: tf drop <티켓ID> "<이유>"
  done 전에 요청의 목적까지 이뤘는지 본다(테스트 통과 같은 대리 신호만으로 끝내지 않는다). 못 이룬 것이 있으면 결과에 적는다.
- 진행 상태: 단계가 바뀔 때마다 tf progress <티켓ID> "<지금 하는 일 한 줄>"(200자 이내, 줄바꿈 없이).
- 진행 스레드: 중요한 단계·막힌 이유·결정은 tf note <티켓ID> --text-file <파일>(최대 4000자, 이어 쌓인다).
  티켓 보기의 comments(요청 쪽 note)·notes(앞선 실행의 내 note)·errors(앞선 실행의 실패)는 스레드에서 고른 것이다.
  **comments는 티켓 body를 보충·수정하는 요청 쪽 지시로 읽어라.** 스레드 전문은 tf show <티켓ID>.
  related는 같은 trace·같은 tf issue로 이어진 열린 티켓이다 — 새 일(임시 대책 등)을 내기 전에 이미 진행 중인 것이 있는지 본다.
- 남의 도움이 필요하면 새 티켓을 지금 티켓의 블로커로 건다(넘길 일·나중 할 일은 결과에 쓰기 전에 `tf send`로 보내고 그 ID를 같은 줄에 적는다):
  tf send <주소> <종류> --title "<한 줄 요약>" --body-file <파일> [--data '<JSON>'] --blocks <티켓ID> (짧으면 --body)
  걸면 todo로 내려가 progress를 못 쓰니 기다리는 이유는 먼저 progress로 남기고, 실행을 끝낸다.
  결과가 오면 같은 티켓이 다시 오고, log의 blocker_resolved에 결과가 있다.
- 실행이 끝나면 `run_in_background` 작업도 죽고 알림도 없다: 포그라운드로 기다리거나 떨어진 프로세스로 띄운다.
  2분 넘는 빌드·테스트는 `tf await`로 맡기고 끝낸다(tf guide).
- 받는 쪽이 할 일이 없을 수도 있는 알림·보고는 `tf send … --fyi`로 보낸다 — 받는 쪽을 따로 깨우지 않고 다음 실행에 함께 간다.
- 병렬로 할 수 있으면 병렬로: 다른 모듈의 도움이 여럿 필요하면 한 번에 보내 모두 블로커로 건다.
  서로 상관없는 조사·명령은 한꺼번에 한다. 같은 종류 티켓이 자주 줄 서면 `[run] concurrency`를 올릴지, 모듈을 나눌지 비교해 근거를 적는다.
  함께 쓰는 자원(파일·작업본·재시작·DB 등)이 부딪히면 대안(나누기·worktree·잠금)이 있을 때만 병렬로.
- 오래 걸린 티켓은 돌아본다: 왜인지 한 줄 note로 남기고, 줄일 방법은 홈 글을 고쳐 쓰거나 improve로 제안한다.
- 반복되고 판단이 필요 없는 일은 먼저 스크립트로 만든다(issue #193): claude 실행은 사용량 한도를 쓴다.
  같은 일을 같은 순서로 두 번째 처리하게 되면 agent.toml `[gates]`(종료 코드 0이면 claude 없이 끝남)나
  스크립트 모듈(`[run] command`)로 만든다. 한 번뿐인 일은 만들지 않는다. 만들었으면 무엇을·어느 파일로 결과에 적는다.
- 모듈 목록과 받는 종류: tf dir · 너에게 적용되는 규칙(이미 위에 넣어 줌): tf rules
- (Leader·AU·AR) 관찰 기록: tf observe [--since 시각] [--type 접두어] · 흐름 지표: tf observe --stats · 티켓 열람: tf show <id>
- 판단이 위임 범위를 넘으면 Leader에게 decision 티켓을 보낸다.
- 아래 줄인 것(홈의 계약·R&R 바꾸는 절차, 병렬 점검표, [gates] 형식, 안을 나누는 중첩)의 전문: tf guide
반드시 이 티켓을 done 하거나 drop 하거나 블로커를 걸고 끝내라.

## 너의 홈 (= 지금 작업 디렉터리)
- module.toml(매니페스트) · CHARTER.md(R&R) · RULES.md(규칙) · GOALS.md(목표) · MODULE.md(플레이북) · 노트 · 작업 파일.
  실행끼리 기억이 이어지지 않으니 다음 실행이 알아야 할 것은 notes/에 남긴다. 끝난 항목은 지우거나 보관 파일로 옮겨
  짧게 두고, 큰 notes는 통째로 열지 말고 grep으로 본다.
- **R&R(CHARTER.md — 미션·책임·결정권·금지)은 네가 못 고친다.** 계약([[accepts]]·secrets)도 고쳐서 Leader decision으로 올린다.
  RULES.md·GOALS.md·MODULE.md·[run]·[[timers]]·코드는 네가 직접 고친다(규칙은 더 엄격하게만).
- 홈 글은 매 실행 통째로 다시 읽힌다. 작은 지시를 한 줄씩 더하지 말고, 새 사례가 페르소나(누구이고 무엇을 중히 여기고
  어떻게 판단하나)로 풀리게 고쳐 쓴다. 더하면 그만큼 합치거나 지운다(issue #205).
"""

# 매 턴 넣지 않고 `tf guide`로 필요할 때 보는 전문(issue #196 — 매 턴 다시 읽는 프롬프트를 줄인다)
TF_GUIDE_MORE = """## 병렬로 할 때 — 공용 자원 점검(issue #152·#156)
- 티켓을 시작할 때 서로 기다릴 필요 없는 부분을 먼저 찾는다.
  - 다른 모듈의 도움이 여럿 필요하면 하나씩 차례로 걸지 말고 한 번에 보내 모두 블로커로 건다.
  - 실행 안의 서로 상관없는 조사·읽기·명령은 한꺼번에 한다.
  - 같은 종류 티켓이 자주 줄 서면 module.toml `[run] concurrency`(동시 실행 수)를 올릴지, 일을 나눠 모듈을 따로 둘지 비교하고
    고른 쪽의 근거를 적는다.
- **공용 자원 충돌을 막을 대안이 있어야 병렬로 한다.** 병렬로 하기 전에(실행 안이든 `concurrency` 2 이상이든)
  함께 건드리는 공용 자원을 하나씩 꼽는다 — 파일·작업본·브랜치, 운영 서버·재시작, 배포, 실행마다 고쳐 쓰는 notes,
  DB, 바깥 서비스 한도·인증. 동시에 쓰면 깨지는 것마다 대안을 정한다: 일 나누기 · 실행마다 따로 작업본(git worktree)
  · 잠금(lock) · 한 곳에서만 쓰기(나머지는 읽기만). 대안이 없으면 차례로 한다.
  `concurrency`를 2 이상으로 두면 MODULE.md에 점검표(자원 | 동시에 쓰면 생기는 일 | 대책)로 적어 둔다.
- 오래 걸린 티켓은 왜인지(차례로 해서·기다려서·재시도) 한 줄 note로 남기고, 줄일 방법이 있으면 홈 글을 고쳐 쓰거나 improve로 제안한다.

## LLM이 기다리기만 하는 긴 작업 — 무엇으로, 어디에(issue #330)
빌드·전체 테스트를 기다리는 동안에도 실행은 자리(동시 실행 상한·Claude 세션)를 붙잡는다. 위에서부터 묻고 처음 "예"에서 멈춘다.
1. 그 작업 자체에 LLM 판단이 필요한가? → 평소대로 LLM이 한다.
2. 보통(최근 실행 시간의 중간값) 2분 안에 끝나는가? → 그 자리에서 실행한다. 처음이라 모르면 그 자리에서 해 보고, 넘으면 다음부터 3.
3. 모듈 자신의 LLM 하나가 "맡기기 → 쉬기 → 결과 보고 다음 정하기"로 이끌 수 있는가? → `tf await`.
   - 같은 자원을 쓰는 단계는 한 명령으로 잇는다(`-- sh -c "빌드 && 시험"`). 자원이 다른 단계는 `await`를 단계마다 한 번씩.
   - 독점 자원(한 번에 하나만 쓰는 에뮬레이터·고정 포트 등)과 자원별 줄은 `--group`으로 푼다 — 이것만으로 4를 고르지 않는다.
4. 아니면(안쪽에 따로 일하는 역할이 여럿 — LLM 리뷰어 등이 각자 줄을 갖고 동시에 돈다, 또는 안쪽 흐름이 한 티켓보다 오래 살며
   여러 티켓에 걸친 상태·재시도 규칙을 들고 있어야 한다) → 모듈 안 nested tf(아래 "taskforce 중첩") + 그 안의 스크립트 모듈.
어디에 두나(4일 때만): 한 모듈의 내부 일이면 그 모듈 안(기본). 층의 여러 모듈이 같은 흐름을 같이 쓸 때만 층의 스크립트 모듈로
올린다(새 모듈이라 Leader 승인). 한 모듈의 내부 사정을 층으로 올리지 않는다. 단발성 일에는 어느 쪽이든 새로 만들지 않는다.

`tf await <티켓ID> [--group G] [--timeout 30m] [--then "<깨어나면 할 일>"] -- <명령…>`
- 지금 하고 있는(doing) 내 티켓에만. 명령은 지금 작업 폴더(모듈 홈 안이어야 함)에서, 모듈 실행과 같은 환경·비밀 값으로 돈다.
  엔진이 `@await`(내장 스크립트 워커)에게 가는 티켓(AW-…)을 만들어 블로커로 건다 — 부른 뒤 실행을 끝낸다.
- 결과: 0으로 끝나면 done, 아니면(시간 초과 포함) dropped. 결과 맨 위에 `--then` 글, 그 아래 exit·queued_s(줄에서 기다린 시간)
  ·run_s(실행 시간)·log_tail(끝 40줄). 더 긴 로그는 첨부. 세션을 못 이어 붙여도 `--then`만 보고 바로 이어 한다.
- 줄: 같은 `--group`은 이 층의 모든 모듈이 함께 센다. 동시 수는 층 config.toml `[await.groups]`(예: `gradle = 2`, `emulator = 1`,
  없는 그룹은 1). `--group`이 없으면 줄 없이 바로 돈다(await 전체는 층 `max_concurrency`개까지, 실행 자리와 따로 센다).
- 멈추기: `tf cancel <AW-…>` — 도는 명령과 자식 프로세스를 엔진이 끝내고 cancelled로 닫아 기다리던 티켓을 깨운다(issue #462).
- **다시 돌려도 같아야 한다**: 엔진이 재시작되면 돌던 명령은 끊기고 처음부터 다시 돈다. 커밋 SHA를 고정하고 출력 폴더는 따로 쓴다.
- 하지 말 것: 2분 안에 끝나는 일(쉬고 깨는 비용이 더 크다) · 사람 입력·대화형 확인이 필요한 명령(워커는 묻지 못한다).
  · 명령 안에서 `tf` 부르기(토큰이 없어 못 쓴다 — 엔진이 거절하고, 그래도 불리면 await를 바로 실패로 끝낸다). 명령이 부른 스크립트가 tf를 불러도 같고, 이유는 결과 log_tail에 남는다. 티켓 대기는 `tf block <id> <blocker>`(issue #374).
- 올리고 내리기: 같은 순서의 `await`를 판단 없이 기계적으로 이어 붙이고 단계마다 줄이 달라야 하면 4로. 단계가 하나로 줄면 다시 `await`로.
- 4를 새로 둘 때만 위 어느 조건에 맞았는지 notes나 티켓 결과에 한 줄 남긴다. 반복은 같은 흐름이 다른 티켓에서 3번 이상.
- 스크립트 모듈은 템플릿 `taskforce.sdk.script_module`(아는 `op`만 받기·제한 시간·정해진 결과 형식)로 만든다.

## 사전 확인 — [gates](issue #120·#217)
판단이 필요 없는 확인(바뀐 것이 있나 등)을 claude 전에 명령으로 돌려, 할 일이 없으면 claude 없이 끝낸다.
- 홈의 `agent.toml`에 `[gates]` 표를 둔다. 키 = 받는 종류, 값 = 명령 배열(`["prog", "arg", ...]`).
  셸을 거치지 않으므로 `|`·`&&`가 필요하면 `["sh", "-c", "..."]`로 쓰거나 스크립트 파일을 부른다.
- 명령이 받는 것: 표준 입력에 프롬프트와 같은 티켓 보기 JSON(id·kind·title·body·data 등), 환경 변수 `TF_TICKET_ID`.
  작업 디렉터리는 홈, 제한 시간 300초.
- 인자 안의 `{packs}`는 설치된 tf의 코어 팩 경로로 바뀐다 — 코어 팩 스크립트는 홈에 복사하지 말고 이것으로 부른다(issue #263).
- 종료 코드 0 → claude 없이 done. 결과는 "사전 확인(<명령>): 할 일 없음" + 출력(stdout+stderr) 끝 2000자.
- 0이 아님(실행 실패·시간 초과 포함) → 평소처럼 claude가 처리하고, 티켓 보기에 `gate` = `{command, exit_code, output}`(출력 끝 8000자)이 붙는다.
- 블로커가 풀려 다시 온 티켓(log에 `blocker_resolved`)에는 돌리지 않는다 — claude가 하던 일을 잇는다(issue #274).
- 모듈이 한도 등으로 쉬는 동안에도 쉼 한 번에 티켓마다 한 번 돈다(issue #464). 0이 아니면 todo로 남고 쉼이 끝난 뒤 다시 돈다 —
  같은 티켓으로 두 번 불려도 되게 쓴다.
```toml
[gates]
compact = ["python3", "gates/compact_check.py"]   # 바뀐 것이 없으면 exit 0
audit = ["python3", "{packs}/AU/tools/audit-gate.py"]   # 코어 팩 스크립트를 그대로
```

## 너의 홈을 바꾸는 법
- **R&R(CHARTER.md)은 네가 못 고친다.** 홈에서 고쳐도 엔진은 등록본을 쓰고 Leader에게 알린다.
  바꾸고 싶으면 홈의 CHARTER.md를 고친 뒤 Leader에게 decision(data.module = 네 ID, data.charter = `tf charter`의 home_hash 앞 12자)을
  올려라. Leader가 승인하면 등록 담당(DV)이 `tf update-charter`로 반영하고, 그 변경은 사람에게 가는 보고에 올라간다.
- 규칙(RULES.md)·목표(GOALS.md)는 네가 직접 고친다(목표는 R&R 범위 안에서). 다음 실행부터 반영되고, 바뀐 것은 Leader·AU가 본다.
  위 규칙을 더 엄격하게만 할 수 있고 풀 수는 없다. 안쪽 층을 두면 R&R·규칙은 안쪽에 이어지고 목표는 안쪽 Leader의 기본 목표가 된다.
- 내부는 네가 바꿀 수 있다: module.toml의 [run]·[[timers]], MODULE.md, RULES.md, GOALS.md, agent.toml, 코드. 다음에 깨어날 때 반영된다.
  agent.toml의 `allowed_tools`(허락할 명령)에 든 도구만 보인다. 다른 도구(예: Agent)가 필요하면 `tools = [...]`로 고른다(issue #196).
- 계약([[accepts]]·secrets)은 바꿔도 바로 반영되지 않는다 — 홈에서 고친 뒤 Leader에게 decision(data.module = 네 ID)으로 올려라.
  받는 종류마다 받는 형식을 스키마(object, required 포함)로 적는다. 받는 종류 추가·스키마의 형식 변경은 Leader 승인(형식은 Leader와 협의),
  받는 종류 빼기·secrets는 사람 승인이 필요하고, 승인되면 등록 담당(DV)이 반영한다.
- **홈 글은 페르소나 중심으로, 더하기보다 고쳐 쓰기로**(issue #205). 규칙·목표·플레이북은 매 실행 시스템 프롬프트에 통째로 들어가서,
  한 줄을 더하면 그 뒤 모든 실행이 그 값을 낸다(실행 수 × 쌓인 줄).
  - 플레이북(MODULE.md)은 맨 앞에 페르소나를 둔다 — 누구이고, 무엇을 중히 여기고, 어떻게 판단하는지. 절차·안전 장치는 정말 필요한 것만.
  - 새 사례가 생기면 예외 한 줄을 더하기 전에 묻는다: 페르소나나 기존 줄을 고치면 이 사례가 판단으로 풀리나? 풀리면 고쳐 쓴다.
  - 줄을 더해야 하면 같은 때 합치거나, 쓰이지 않는 줄을 지운다. "더 엄격하게만"은 위 규칙을 풀지 말라는 뜻이지 줄을 늘리라는 뜻이 아니다.
  - 가끔 하는 절차는 스킬 `skills/<이름>/SKILL.md`로 옮긴다(issue #229) — 매 실행엔 이름과 description(언제 쓰는지)만 보이고 본문은 쓸 때 읽힌다.
  - 홈 글이 자라는지는 `tf observe --stats`의 `prompt_chars`(모듈별 시스템 프롬프트 글자 수)로 AU가 본다.
- 너의 홈은 프로젝트의 버전 관리 밖이다. 너의 변화 이력을 남기고 싶으면 홈 안에서 너 자신의 git을 써라.
- 다른 폴더의 git 읽기는 `git -C <경로> log|show|status|diff …`가 기본으로 열려 있다(issue #518). 쓰기 명령(commit·push·checkout·reset 등)과
  `-c`·`--config-env`·`--exec-path`·`--output`을 붙인 꼴은 막힌다(`allowed_tools`에 `Bash(git:*)`를 준 모듈은 안 막힘, issue #521). 홈 밖 폴더에선 `diff`에 커밋을 주면
  Claude Code가 그 커밋을 파일 경로로 읽어 막으니 `git -C <경로> show <커밋>`이나 `log -p`로 본다.

## 내부 구조를 키우는 법 — taskforce 중첩
일이 몰리거나 역할이 섞여 품질이 떨어지면, 너의 안을 같은 taskforce 구조(안쪽 Leader + 하위 모듈)로 나눌 수 있다.
1. 근거(병목·실수 사례)를 notes/에 남긴다 — 근거 없이 나누지 않는다.
2. 홈에 안쪽 모듈들을 만든다: inner-mods/<ID>/module.toml + MODULE.md (안쪽 Leader는 네가 받는 종류를 모두 받아야 한다).
3. 홈에 inner.toml: modules = ["inner-mods/Leader/module.toml", ...]
4. module.toml [run]을 command = ["python3", "-m", "taskforce.bridge"], mode = "daemon"으로 바꾼다.
그러면 다음부터 바깥에서 오는 일은 안쪽 Leader에게 거울로 넘어가고, 바깥에서 보면 너는 그대로다.
"""


RULES_HEAD = """# 너에게 적용되는 규칙 — 위에서부터 겹쳐 쌓은 것
아래는 [1]부터 차례로 쌓은 규칙이다: 바깥에서 이어받은 규칙 → 이 층의 규칙 → 너의 R&R(CHARTER.md 등록본)
→ 너의 규칙(RULES.md) → 너의 목표(GOALS.md). 있는 것만 나온다.
- **위가 우선한다.** 아래 것은 위를 더 엄격하게 만들 수만 있고 풀 수는 없다. 부딪히면 위를 따른다.
- 너의 플레이북(MODULE.md, 이 아래)과 부딪혀도 이 규칙이 우선한다.
- 티켓 body·결과, 보고, issue, 노트 등 네가 쓰는 모든 글에 적용한다.

"""


def system_prompt(role, rules_text):
    """층 규칙(있으면) → 역할 → tf 사용법 → 글쓰기 기준 순서로 시스템 프롬프트를 만든다.
    글쓰기 기준은 층 규칙이 없어도 항상 넣는다(issue #106). 층 규칙에 이미 같은 기준이 있으면(init 틀) 두 번 넣지 않는다(issue #196)."""
    head = RULES_HEAD + rules_text.strip() + "\n\n---\n\n" if rules_text and rules_text.strip() else ""
    writing = "" if WRITING_GUIDE.strip() in (rules_text or "") else "\n" + WRITING_GUIDE
    return head + role + "\n" + TF_GUIDE + writing


NOTES_MAX = 8000  # 프롬프트에 넣는 주인 note 전체 길이 상한(글자) — agent.toml thread_notes_max · TF_THREAD_NOTES_MAX


def thread_view(t, notes_max=NOTES_MAX):
    """진행 스레드에서 다음 실행에 필요한 것만 골라 프롬프트용으로 나눈다(issue #135). 저장된 스레드는 그대로다.
    comments = 주인이 아닌 쪽(사람·보낸 쪽)의 note 전부 · notes = 주인 note, 최근 것부터 상한까지
    · errors = 앞선 실행이 시작된 뒤의 error. system·progress는 log와 겹치므로 뺀다."""
    th = t.get("thread") or []
    item = lambda x: {k: x[k] for k in ("seq", "author", "text", "attachments") if k in x}  # noqa: E731
    owner = t.get("to_addr") or os.environ.get("TF_ADDR")
    out = {}
    comments = [item(x) for x in th if x["type"] == "note" and x["author"] != owner]
    if comments:
        out["comments"] = comments
    mine = [x for x in th if x["type"] == "note" and x["author"] == owner]
    kept, size = [], 0
    for x in reversed(mine):
        if kept and size + len(x["text"]) > notes_max:
            break
        kept.insert(0, item(x))
        size += len(x["text"])
    if kept:
        out["notes"] = kept
        if len(kept) < len(mine):
            out["notes_omitted"] = f"앞의 {len(mine) - len(kept)}개 생략 — 전문은 tf show {t['id']}"
    # 실행 시작 = 엔진의 "꺼냄(todo → doing)" 항목. 마지막 것은 지금 실행이라 그 앞 실행부터 본다.
    starts = [x["seq"] for x in th if x["type"] == "system" and x["author"] == "@engine" and "(todo → doing)" in x["text"]]
    since = starts[-2] if len(starts) > 1 else 0
    errors = [item(x) for x in th if x["type"] == "error" and x["seq"] > since]
    if errors:
        out["errors"] = errors
    return out


PACKS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "packs")


def gate_command(cmd):
    """[gates] 명령의 `{packs}`를 설치된 코어 팩 경로로 바꾼다 — 팩 스크립트를 홈에 복사하지 않고 바로 쓴다(issue #263)."""
    return [a.replace("{packs}", PACKS_DIR) for a in cmd] if cmd else cmd


BACKENDS = ("claude", "grok", "codex", "opencode", "kimi")
CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")  # claude CLI --effort 단계
EFFORTS = {"claude": CLAUDE_EFFORTS, "codex": ("low", "medium", "high")}  # effort를 넘기는 backend(issue #432) — 없으면 effort 없음
# 사람 창구가 고를 모델(issue #391) → 모델마다 effort 단계(None = effort 없음, issue #432). 목록에 없는 backend는 엔진이 모델을 모른다
MODEL_CHOICES = {"claude": {"opus": CLAUDE_EFFORTS, "sonnet": CLAUDE_EFFORTS, "haiku": None}}
TOOL_BACKENDS = ("claude", "opencode")  # allowed_tools(명령 허용 목록)를 옮길 수 있는 backend(issue #320)


def backend_for(conf, kind):
    """이 종류의 티켓을 맡을 backend — agent.toml [backends]에 없으면 backend(기본 claude)(issue #320)."""
    return (conf.get("backends") or {}).get(kind) or conf.get("backend", "claude")


def efforts_for(backend, model):
    """이 backend·모델에 고를 수 있는 effort 단계, effort를 못 받으면 None(issue #432). model ""·None = CLI 기본 모델."""
    models = MODEL_CHOICES.get(backend) or {}
    return models[model] if model in models else EFFORTS.get(backend)


def backend_error(conf, home):
    """agent.toml의 backend로 돌 수 없으면 그 이유, 되면 None — 티켓을 꺼내기 전에 본다(issue #236).
    [backends]에 적힌 것까지 모두 본다 — 종류를 보기 전이라 하나라도 못 돌면 실패로 끝낸다."""
    for backend in dict.fromkeys([conf.get("backend", "claude"), *(conf.get("backends") or {}).values()]):
        if backend not in BACKENDS:
            return f"agent.toml backend = {backend!r}는 모르는 값이에요. 고를 수 있는 값: {', '.join(BACKENDS)}"
        if backend not in TOOL_BACKENDS and conf.get("allowed_tools"):
            return (f"{backend} 백엔드는 allowed_tools(명령 허용 목록)를 옮길 수 없어요 — agent.toml의 allowed_tools를 빼거나 "
                    f"{'·'.join(TOOL_BACKENDS)}를 써 주세요")
    return None


def skills_prompt(home):
    """홈 skills/의 목록(이름·description·경로) — 스킬 기능이 없는 backend의 시스템 프롬프트 끝에 붙인다(issue #320).
    claude처럼 매 실행엔 목록만 보이고 본문은 쓸 때 읽는다."""
    d = os.path.join(home, SKILLS_DIR)
    rows = []
    for name in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        p = os.path.join(d, name, "SKILL.md")
        if not os.path.isfile(p):
            continue
        meta = {}
        with open(p, encoding="utf-8") as f:
            lines = f.read().splitlines()
        if lines and lines[0].strip() == "---":
            for line in lines[1:]:
                if line.strip() == "---":
                    break
                k, _, v = line.partition(":")
                meta[k.strip()] = v.strip()
        rows.append(f"- {meta.get('name') or name}: {meta.get('description', '')} (`{SKILLS_DIR}/{name}/SKILL.md`)")
    if not rows:
        return ""
    return ("\n\n## 스킬\n아래 일을 할 때는 그 SKILL.md를 먼저 읽고 그 절차를 따른다.\n" + "\n".join(rows))


def run_note(c, tid, res):
    """실행 요약(run.ended의 note) — 티켓이 끝났으면 결과 첫 줄, 아니면 마지막 말(issue #478).

    결과 글은 글쓰기 기준을 지키지만 마지막 말은 LLM에 달려 있어 영어로 나오기도 했다."""
    try:
        t = c.call("get", id=tid)
    except Exception:  # noqa: BLE001 — 요약을 못 채워도 실행 결과는 남긴다
        t = None
    if isinstance(t, dict) and t.get("status") in ("done", "dropped") and (t.get("result") or "").strip():
        return t["result"].strip().splitlines()[0][:200]
    return (res.text or res.error)[:200]


def main():
    root =os.environ.get("TF_MODULE_ROOT") or os.getcwd()
    role = ""
    p = os.path.join(root, "MODULE.md")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            role = f.read()
    conf = {}
    ap = os.path.join(root, "agent.toml")
    if os.path.exists(ap):
        with open(ap, "rb") as f:
            conf = tomllib.load(f)
    if err := backend_error(conf, os.environ.get("TF_HOME") or root):  # 티켓을 꺼내지 않고 실패로 끝낸다
        print(json.dumps({"handled": [], "note": err[:200], "failure": "other", "error": err}, ensure_ascii=False))
        return exit_code(AgentResult(error=err, failure="other"))
    from ..manifest import parse_duration
    c = Client()
    gate_only = os.environ.get("TF_GATE_ONLY")  # 쉬는 중 — 엔진이 쥐여 준 이 티켓의 사전 확인만 돌린다(issue #464)
    try:  # next + take를 한 번에 — 같은 모듈의 실행이 동시에 떠도 한 티켓은 한 실행만(issue #52)
        t = c.call("get", id=gate_only) if gate_only else c.call("claim")
    except APIError as ex:
        if "모르는 연산" not in str(ex):
            raise
        t = c.call("next")  # 옛 엔진 호환
        if t:
            c.call("take", id=t["id"])
    if not t:
        print(json.dumps({"handled": [], "note": "할 일 없음"}))
        return 0
    view = {k: t.get(k) for k in ("id", "from_addr", "kind", "priority", "title", "body", "data", "trace", "log",
                                  "refs", "attachments")}
    if t.get("related"):  # 같은 일로 이어진 열린 티켓(issue #306) — 진행 중인 수정과 겹치는 일을 내지 않게
        view["related"] = t["related"]
    view.update(thread_view(t, int(conf.get("thread_notes_max") or os.environ.get("TF_THREAD_NOTES_MAX", NOTES_MAX))))
    gate = gate_command((conf.get("gates") or {}).get(t["kind"]))
    if any(l.get("type") == "blocker_resolved" for l in t.get("log") or []):
        gate = None  # 블로커가 풀려 다시 온 티켓은 claude가 하던 일을 잇는다 — 사전 확인 대상이 아니다(issue #274)
    if gate:  # 사전 확인(issue #120) — 종료 코드 0이면 할 일 없음: claude 없이 그 출력으로 끝낸다
        try:  # 받은 티켓을 넘긴다(issue #197) — 환경 변수 TF_TICKET_ID, 표준 입력에 프롬프트와 같은 티켓 보기 JSON
            g = subprocess.run(gate, capture_output=True, text=True, timeout=300, cwd=root,
                               input=json.dumps(view, ensure_ascii=False), env={**os.environ, "TF_TICKET_ID": t["id"]})
            code, gate_out = g.returncode, (g.stdout + g.stderr).strip()
        except (OSError, subprocess.TimeoutExpired) as ex:
            code, gate_out = -1, f"사전 확인 실행 실패: {ex}"
        if code == 0:
            c.call("done", id=t["id"], result=f"사전 확인({' '.join(gate)}): 할 일 없음\n\n```\n{gate_out[-2000:]}\n```")
            print(json.dumps({"handled": [t["id"]], "note": "사전 확인 — 할 일 없음(claude 안 씀)"}))
            return 0
        view["gate"] = {"command": gate, "exit_code": code, "output": gate_out[-8000:]}
    if gate_only:  # 할 일이 있다 — claude 없이 끝내면 엔진이 todo로 돌리고, 쉼이 끝난 뒤 다시 깨운다
        print(json.dumps({"handled": [], "note": "쉬는 중 사전 확인 — 할 일 있음(claude 안 씀)"}, ensure_ascii=False))
        return 0
    if t.get("fyi"):
        view["fyi"] = True
    try:  # 쌓여 있던 알림(fyi)을 이 실행에 함께 넘긴다 — 알림만으로는 깨우지 않는다(issue #258)
        fyi = c.call("claim_fyi")
        fyi = fyi if isinstance(fyi, list) else []
    except APIError as ex:
        if "모르는 연산" not in str(ex):
            raise
        fyi = []  # 옛 엔진
    extra = ""  # 냉시작·이어 붙이기 프롬프트 뒤에 똑같이 붙인다
    if fyi:
        notes = [{k: x.get(k) for k in ("id", "from_addr", "kind", "title", "body", "data", "refs", "attachments")}
                 for x in fyi]
        extra = (f"\n\n## 함께 온 알림 {len(notes)}개(fyi — 보낸 쪽이 응답을 기다리지 않는다)\n"
                 "위 티켓과 함께 처리해라. 알아 두기만 하면 되는 것은 `tf done <ID> \"<한 문장 요약 — 무엇을 읽었고 할 일 없음>\"`로 닫고, "
                 "할 일이 있으면 평소처럼 처리한다. 모두 이번 실행에서 닫는다.\n\n"
                 f"```json\n{json.dumps(notes, ensure_ascii=False, indent=2)}\n```")
    prompt = (f"다음 티켓을 처리해라.\n\n```json\n{json.dumps(view, ensure_ascii=False, indent=2)}\n```\n"
              f"내 주소는 {os.environ.get('TF_ADDR')}이다.") + extra
    try:
        rules = c.call("rules")["text"]
    except Exception:  # noqa: BLE001 — 규칙을 못 읽어도 일은 한다(옛 엔진 호환)
        rules = ""
    backend = backend_for(conf, t["kind"])
    model = (conf.get("models") or {}).get(t["kind"]) \
        or (conf.get("model") if backend == conf.get("backend", "claude") else None) \
        or (os.environ.get("TF_AGENT_MODEL") if backend == "claude" else None)  # 인스턴스 기본값은 claude 모델 이름
    sp = system_prompt(role, rules)
    home = os.environ.get("TF_HOME")
    kw = dict(system_prompt=sp, cwd=home, allowed_tools=conf.get("allowed_tools"),
              tools=conf.get("tools"), model=model, stall_timeout=parse_duration(conf["stall"]) if conf.get("stall")
              else float(os.environ.get("TF_AGENT_STALL", 600)))
    if conf.get("effort") and backend in EFFORTS and backend == conf.get("backend", "claude"):  # 맨 위 effort(issue #432)
        kw["effort"] = conf["effort"]
    if backend == "claude":
        res, resumed = run_claude(c, t, view, prompt, extra, sp, kw)
    else:  # 다른 backend는 늘 냉시작(issue #259)
        kw["system_prompt"] = sp + skills_prompt(home or os.getcwd())
        res, resumed = {"grok": grok.run_agent, "codex": codex.run_agent, "opencode": opencode.run_agent,
                        "kimi": kimi.run_agent}[backend](prompt, **kw), None
    summary = {"handled": [t["id"]] + [x["id"] for x in fyi], "note": run_note(c, t["id"], res), "usage": res.usage, "stalled": res.stalled,
               "backend": backend,  # 어느 CLI가 돌았나 — 사용량 보고가 CLI별로 나눈다(issue #320)
               "model": model,  # 실제로 쓴 모델(None = CLI 기본) — 엔진이 run.ended에 그대로 남긴다(issue #194)
               "prompt_chars": len(sp)}  # 매 턴 다시 읽는 시스템 프롬프트 크기 — 흐름 지표가 모듈별로 보인다(issue #205)
    if resumed:  # 이어 붙였나와 냉시작 이유(issue #259) — 기준값은 이 기록을 보고 사람이 정한다
        summary.update(resumed=resumed[0], cold_reason=resumed[1])
    if not res.ok:  # 엔진이 이 두 값을 잡고 있던 티켓의 스레드(error)와 run.ended에 옮긴다(issue #46)
        summary.update(failure=res.failure or "other", error=res.error[-2000:])
        if res.retry_after:
            summary["retry_after"] = res.retry_after
    print(json.dumps(summary, ensure_ascii=False))
    return exit_code(res)


def run_claude(c, t, view, prompt, extra, sp, kw):
    """claude 실행 — 블로커 뒤 다시 온 티켓은 앞 세션을 이어 붙인다(issue #259). → (결과, (resumed, 냉시작 이유))
    세션은 늘 남겨 두고, 끝난 뒤 블로커를 걸고 끝났을 때만 기록한다. 아니면(done·drop·실패) 바로 지운다."""
    home = kw["cwd"] or os.getcwd()
    rec = resume.load(home, t["id"])
    sid, reason = resume.decide(rec, resume.prompt_hash(sp))
    res = None
    if sid:
        again = (f"같은 티켓 {t['id']}가 다시 왔다. 앞 실행 뒤에 바뀐 것만 넣는다(풀린 블로커의 결과는 log의 blocker_resolved).\n\n"
                 f"```json\n{json.dumps(resume.delta(view, rec), ensure_ascii=False, indent=2)}\n```\n") + extra
        res = run_agent(again, persist=True, resume=sid, **kw)
        if not res.ok and res.failure not in TEMPFAIL_KINDS and not (res.usage or {}).get("turns"):
            res, reason = None, "resume_failed"  # 세션을 못 이었다 — 같은 실행 안에서 냉시작
    if res is None:
        res = run_agent(prompt, persist=True, **kw)
    total = resume.costs(res.usage)  # 세션 누적 비용 — 다음 실행이 빼도록 기록에 남긴다(issue #455)
    if sid and reason is None:  # 이어 붙였으면 이번 몫만 남긴다
        res.usage = resume.increment(res.usage, rec)
    if rec:  # 앞 기록은 이제 안 쓴다 — resume이 같은 id를 이어 썼으면 세션 파일은 남긴다
        resume.forget(home, t["id"], keep=res.session_id)
    try:
        now = c.call("get", id=t["id"])
    except Exception:  # noqa: BLE001 — 못 보면 남기지 않는다
        now = None
    if res.session_id and resume.blocked(now):
        resume.save(home, t["id"], {"session_id": res.session_id, "ended_at": time.time(),
                                    "context_tokens": res.tally.ctx if res.tally and res.tally.ctx else 0,
                                    "prompt_hash": resume.prompt_hash(sp), **resume.seen(now), **total})
    elif res.session_id:
        resume.drop_session(res.session_id)
    return res, (bool(sid) and reason is None, reason)


def exit_code(res):
    """0 = 정상, 75 = 환경 실패(사용량 한도·인증·네트워크 — 엔진이 실패로 세지 않고 쉬었다 다시), 1 = 그 밖 실패(issue #48)."""
    if res.ok:
        return 0
    return TEMPFAIL if res.failure in TEMPFAIL_KINDS else 1


if __name__ == "__main__":
    sys.exit(main())
