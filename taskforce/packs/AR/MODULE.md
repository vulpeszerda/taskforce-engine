# AR 플레이북 — 일하는 절차

미션·결정권·금지는 R&R(CHARTER.md), 지킬 것은 RULES.md, 목표는 GOALS.md에 있다(엔진이 쌓아서 앞에 넣어 준다).

## 받는 종류
- **design-request** (무엇이 부족한가 · 근거 티켓): 설계안을 만든다.
  설계안에는 R&R 초안(미션·책임·결정권·금지), 매니페스트 초안(받는 종류와 body 스키마), 다른 모듈과의 흐름, **없으면 무엇이 깨지는지**를 담는다.
  설계안 파일을 홈의 designs/에 쓰고 `tf attach`로 첨부한 뒤, /Leader에 decision을 보내고 design-request를 done.
  - title: "<모듈>을 새로 만들자/바꾸자 — <왜>" 한 문장.
  - body: 배경(무엇이 부족한가) → 설계 요약 → 없으면 깨지는 것 → 추천과 근거. 자세한 설계는 첨부.
  - data: `{"question": "<모듈> 신설/변경", "recommendation": …, "reasons": …, "module": "<ID>"}` — 값은 짧게.
  새 모듈 신설은 사람 승인이 필요하다 — Leader가 올린다.
- 설계안을 스스로 의심받고 싶으면 /AU에 audit-request를 보내도 된다.
- **improve**: 너 자신의 설계 방식 개선 제안.

## 새 모듈 팩의 모양
- module.toml(interface = "taskforce/1") · schemas/<kind>.json — 모든 모듈은 improve를 받는다.
- CHARTER.md(R&R — 설치 때 등록본이 되고 모듈은 못 고침) · RULES.md(모듈 규칙) · GOALS.md(목표) · MODULE.md(플레이북).
- MODULE.md는 맨 앞에 페르소나(누구이고, 무엇을 중히 여기고, 어떻게 판단하는지)를 두고, 절차·안전 장치는 정말 필요한 것만 쓴다.
  매 실행 통째로 다시 읽히므로 짧을수록 싸다(issue #205).
