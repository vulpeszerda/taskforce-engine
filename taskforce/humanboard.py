"""사람의 답 처리 — 최상위 @up 티켓에 사람(@outer) 이름으로 답한다(OPERATIONS D10, issue #4).

대시보드(dashboard.py, issue #39)의 답하기와 `taskforce human apply`가 같은 규칙(answer)을 쓴다.
apply는 이 형식의 텍스트를 받는다(옛 결정 보드의 '답변 모아 복사'와 같은 형식):
    결정 보드 답변
    - UP-12 | 채택 | 코멘트        (옛 번호 T-000012도 그대로 받는다)
"""
import re

CHOICES_DECISION = ("채택", "수정 채택", "기각", "보류")
CHOICES_REPORT = ("확인",)


def choices(kind):
    return CHOICES_DECISION if kind == "decision" else CHOICES_REPORT


def answer(engine, tid, choice, note=""):
    """사람에게 온 티켓 하나에 답한다. (선택, 처리 내용)을 돌려준다 — 처리하지 못하면 선택 자리에 "건너뜀".
    보류는 코멘트만 log에 남기고 티켓은 그대로 둔다. 보고에 단 코멘트는 Leader에게 피드백 지시로 보낸다(T-0062)."""
    note = (note or "").strip()
    t = engine.store.ticket(tid)
    if not t or t["to_addr"] not in ("@up", "@up:AU"):
        return "건너뜀", "사람에게 온 티켓이 아니에요"
    if t["status"] not in ("todo", "doing"):
        return "건너뜀", f"이미 {t['status']}"
    if choice == "보류":
        with engine.store.tx():
            engine.store.add_log(tid, "human_note", {"choice": "보류", "note": note})
        return "보류", "코멘트만 기록"
    result = f"{choice} — {note}" if note else choice
    engine.done("@outer", tid, result)
    if t["kind"] == "report" and note and engine._mod(engine.cfg["leader"]):
        text = f"[{tid} 보고에 대한 피드백] {note}"
        fb = engine.send("@outer", engine.cfg["leader"], "directive",
                         f"사람이 보고 {tid}({t['title']})에 코멘트를 달았어요.\n\n{note}",
                         title=f"{tid} 보고에 대한 사람 피드백", data={"text": text, "refs": [tid]}, refs=[tid])
        return choice, f"처리 + 피드백 {fb}"
    return choice, "처리"


_LINE = re.compile(r"^\s*-\s*([A-Z][A-Z0-9]*-\d+)\s*\|\s*([^|]*?)\s*\|\s*(.*)$")


def apply(engine, text):
    """붙여 넣은 답변을 처리한다. (티켓, 선택, 처리 내용) 목록을 돌려준다."""
    out = []
    for line in text.splitlines():
        m = _LINE.match(line)
        if m:
            out.append((m.group(1), *answer(engine, m.group(1), m.group(2), m.group(3))))
    return out
