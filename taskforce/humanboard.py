"""사람의 답 처리 — 최상위 @up 티켓에 사람(@outer) 이름으로 답한다(OPERATIONS D10, issue #4).

대시보드(dashboard.py, issue #39)의 답하기와 `taskforce ticket apply`가 같은 규칙(answer)을 쓴다.
apply는 이 형식의 텍스트를 받는다(옛 결정 보드의 '답변 모아 복사'와 같은 형식):
    결정 보드 답변
    - UP-12 | 채택 | 코멘트        (옛 번호 T-000012도 그대로 받는다)
    - UP-13 | B | 코멘트           (data.options가 있는 decision은 안의 id로 고른다)
    - UP-14 | 결과 붙임 | 실행 결과  (data.human_task가 참인 decision — 사람에게 맡긴 일, issue #148)
    - UP-15 | 넘겼어요 | moonlet.LEADER-3  (relay — 다른 인스턴스로 중계, 코멘트에 받은 쪽 티켓 ID, issue #504)
"""
import json
import re

from .core import TFError

CHOICES_DECISION = ("채택", "수정 채택", "기각", "보류")  # data.options가 없는 decision(옛 티켓과 같음)
CHOICES_OPTIONS_TAIL = ("기각", "보류", "다른 방향")  # data.options가 있으면 각 안 뒤에 붙는다(issue #131)
CHOICES_TASK = ("했어요", "결과 붙임", "못 해요", "보류")  # data.human_task가 참인 decision — 사람에게 맡긴 일(issue #148)
CHOICES_REPORT = ("확인", "다시 해 줘", "후속 지시")
# relay — 다른 인스턴스에 data.text를 그대로 넘겨 달라는 중계 부탁. 사람 창구가 사람에게 묻지 않고 처리한다(issue #504)
CHOICES_RELAY = ("넘겼어요", "못 넘겨요")
NEEDS_NOTE = ("다른 방향", "다시 해 줘", "후속 지시", "결과 붙임", "못 해요", "넘겼어요", "못 넘겨요")  # 코멘트가 없으면 받지 않는다


def _data(t):
    data = t.get("data") or {}
    if isinstance(data, str):
        data = json.loads(data)
    return data if isinstance(data, dict) else {}


def options(t):
    """decision의 data.options 중 id·label이 있는 안 — [{"id", "label", "effect"?, "recommended"?}, …].
    글자 항목은 label로 보고 id는 자리 순서대로 A, B, …를 준다(옛 등록 계약은 글자 목록도 받는다, issue #172)."""
    if t.get("kind") != "decision":
        return []
    opts = _data(t).get("options")
    if not isinstance(opts, list):
        return []
    opts = [{"id": chr(ord("A") + i), "label": o.strip()} if isinstance(o, str) else o for i, o in enumerate(opts)]
    return [o for o in opts if isinstance(o, dict) and o.get("id") and o.get("label")]


def _option_choice(o):
    return f"{o['id']}: {o['label']}" + (" (추천)" if o.get("recommended") else "")


def choices(t):
    """티켓 하나에 고를 수 있는 선택지(문자열 목록). 대시보드 inbox의 choices도 이것이다."""
    if t.get("kind") == "relay":
        return list(CHOICES_RELAY)
    if t.get("kind") != "decision":
        return list(CHOICES_REPORT)
    if _data(t).get("human_task"):
        return list(CHOICES_TASK)
    opts = options(t)
    return [_option_choice(o) for o in opts] + list(CHOICES_OPTIONS_TAIL) if opts else list(CHOICES_DECISION)


def resolve(t, choice):
    """고른 것을 결과에 쓸 선택으로 바꾼다 — 안은 id만 줘도 되고 결과에는 "<id>: <label>"로 남긴다. 선택지가 아니면 None."""
    choice = (choice or "").strip()
    for o in options(t):
        if choice in (str(o["id"]), _option_choice(o)):
            return f"{o['id']}: {o['label']}"
    return choice if choice in choices(t) else None


def answer(engine, tid, choice, note="", attachments=None):
    """사람에게 온 티켓 하나에 답한다. (선택, 처리 내용)을 돌려준다 — 처리하지 못하면 선택 자리에 "건너뜀".
    선택지는 choices(t)를 따르고, NEEDS_NOTE는 코멘트가 있어야 받는다(issue #131).
    보류는 코멘트만 log에 남기고 티켓은 그대로 둔다. 보고에 단 코멘트는 Leader에게 피드백 지시로 보낸다(T-0062).
    attachments(sha256: 참조)는 결과에 붙는다 — 결과가 없는 보류면 그 티켓 스레드 note에 붙인다(issue #450)."""
    note = (note or "").strip()
    attachments = list(attachments or [])
    t = engine.store.ticket(tid)
    if not t or t["to_addr"] not in ("@up", "@up:AU"):
        return "건너뜀", "사람에게 온 티켓이 아니에요"
    if t["status"] not in ("todo", "doing"):
        return "건너뜀", f"이미 {t['status']}"
    picked = resolve(t, choice)
    if picked is None:
        return "건너뜀", f"{t['kind']}에는 {choices(t)} 중 하나로 답해요"
    if picked in NEEDS_NOTE and not note:
        return "건너뜀", f"'{picked}'에는 코멘트가 필요해요"
    choice = picked
    if choice == "보류":
        with engine.store.tx():
            engine.store.add_log(tid, "human_note", {"choice": "보류", "note": note})
        if attachments:
            engine.note("@outer", tid, f"보류 — {note}" if note else "보류", attachments)
            return "보류", "코멘트 기록 + 첨부를 스레드 note에"
        return "보류", "코멘트만 기록"
    result = f"{choice} — {note}" if note else choice
    engine.done("@outer", tid, result, attachments)
    if t["kind"] == "report" and note and engine._mod(engine.cfg["leader"]):
        how = "" if choice == "확인" else f"({choice})"
        text = f"[{tid} 보고에 대한 피드백{how}] {note}"
        fb = engine.send("@outer", engine.cfg["leader"], "directive",
                         f"사람이 보고 {tid}({t['title']})에 '{choice}'로 답하고 코멘트를 달았어요.\n\n{note}",
                         title=f"{tid} 보고에 대한 사람 피드백{how}", data={"text": text, "refs": [tid]}, refs=[tid])
        return choice, f"처리 + 피드백 {fb}"
    return choice, "처리"


_LINE = re.compile(r"^\s*-\s*((?:[A-Za-z0-9_-]+\.)?[A-Z][A-Z0-9]*-\d+)\s*\|\s*([^|]*?)\s*\|\s*(.*)$")


def apply(engine, text, attachments=None):
    """붙여 넣은 답변을 처리한다. (티켓, 선택, 처리 내용) 목록을 돌려준다.
    attachments는 {답 줄에 쓴 티켓 ID: [sha256: 참조, …]} — 그 줄의 답에 붙는다(issue #450).
    답 줄에 없는 티켓의 첨부가 있으면 아무것도 처리하지 않고 거절한다."""
    attachments = attachments or {}
    lines = [m for m in map(_LINE.match, text.splitlines()) if m]
    missing = sorted(set(attachments) - {m.group(1) for m in lines})
    if missing:
        raise TFError(f"첨부한 티켓 {', '.join(missing)}에 대한 답 줄이 없어요")
    return [(m.group(1), *answer(engine, m.group(1), m.group(2), m.group(3), attachments.get(m.group(1))))
            for m in lines]
