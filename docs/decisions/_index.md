# 티켓 (모든 모듈의 큐)

> 모듈 사이의 모든 일은 티켓으로 오간다. 파일 1개 = 티켓 1장(`T-NNNN.md`). 스키마: `CONTRACTS.md` § Ticket.
> **이 폴더의 파일은 손으로 쓰지 않는다** — `python3 harness/ticket.py … --as <에이전트>`로만(사용법: `ticket` 스킬).
> 모듈의 큐 = `assignee`가 그 모듈인 티켓들. `queue: inbox`(외부가 넣음) / `queue: backlog`(자기 리더가 넣음).
> 꺼내는 순서: 우선순위(P0→P3) → 같은 등급이면 inbox 먼저 → 오래된 것 먼저. 에이징: 5 tick 대기마다 +1(최대 P1).
> 보드(모듈별 큐 현황)는 run 종료 시 ORCH가 `runs/`에 스냅샷으로 남긴다.
