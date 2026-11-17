---
name: engine-issue
description: "engine-issue 티켓으로 엔진 레포에 issue를 올릴 때 쓴다 — 등록 명령, 본문 순서, depends-on 표시."
---

# engine-issue (엔진 레포에 issue 등록)

티켓의 title · body, data.evidence(있으면)로 issue를 만든다. issue 링크를 결과로 done.
**플랫폼이 엔진에 하는 일은 issue 등록뿐이다** — 엔진 코드를 고치거나 PR·머지를 하지 않는다(허용된 인스턴스만 스킬 engine-fix).

## 등록
`gh issue create -R vulpeszerda/taskforce-engine -t "<title>" -b "<body + 근거>" -l instance:<인스턴스 이름>` — 본문은 배경 → 문제 → 근거 순서.
(레포 주소는 이 인스턴스가 쓰는 엔진 레포로 바꿔 쓴다.)
- 인스턴스 이름은 티켓 번호 접두어다(`biz-tf.DV-38` → `instance:biz-tf`). 이 라벨로 issue를 고치는 쪽이 사람 issue와 인스턴스 issue를 가른다.
- 라벨이 없다고 거절되면 `gh label create instance:<인스턴스 이름> -R <레포>`로 만들고 다시 올린다.

## 의존 표시
이 issue가 다른 열린 issue가 먼저 끝나야 할 수 있으면 본문에 `depends-on: #N` 줄을 넣는다(여러 개면 `depends-on: #45, #46`).
issue를 골라 처리하는 쪽(사람이든 감시 모듈이든)이 앞 issue가 닫히기 전에는 이 issue를 잡지 않게 하는 표시다
— 여러 issue를 동시에 처리할 때 순서를 지키는 수단이다.
