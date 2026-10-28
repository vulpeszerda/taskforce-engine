"""사람 창구(1단계) — 최상위 @up 티켓을 결정 보드 HTML로, 붙여 넣은 답변을 티켓 처리로(OPERATIONS D10, issue #4).

보드는 정적 HTML이다. 사람이 카드마다 답을 고르고 '답변 모아 복사'를 누르면 이 형식의 텍스트가 나온다:
    결정 보드 답변
    - UP-12 | 채택 | 코멘트        (옛 번호 T-000012도 그대로 받는다)
apply()가 그 텍스트를 받아 해당 티켓을 사람(@outer) 이름으로 처리한다 → 기다리던 블로커가 풀린다.
"""
import html
import json
import re
import time

CHOICES_DECISION = ("채택", "수정 채택", "기각", "보류")
CHOICES_REPORT = ("확인",)

CSS = """
:root{--bg:#f6f6f3;--card:#fff;--ink:#1d1d1f;--sub:#62666b;--line:#e2e2dd;--soft:#f0f0ec;--acc:#2f6fed;--acc-soft:#e8f0ff;--ok:#1f8a5b}
@media (prefers-color-scheme: dark){:root{--bg:#131315;--card:#1c1c1f;--ink:#ececee;--sub:#a2a2aa;--line:#2f2f35;--soft:#25252a;--acc:#7ea6ff;--acc-soft:#1c2740;--ok:#6fd3a0}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.65 -apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Noto Sans KR",sans-serif}
.wrap{max-width:980px;margin:0 auto;padding:36px 20px 120px}h1{font-size:26px;margin:6px 0}.lead{color:var(--sub)}
section{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:22px 24px;margin-top:20px}h2{font-size:19px;margin:0 0 8px}
.card{border:1px solid var(--line);border-radius:14px;padding:14px 16px;margin-top:12px}.hd{display:flex;gap:10px;align-items:baseline;flex-wrap:wrap}
.id{font-weight:800;color:var(--acc)}.tt{font-weight:700}.tag{font-size:12px;padding:2px 9px;border-radius:999px;background:var(--acc-soft);color:var(--acc);font-weight:700}
dl{margin:8px 0 0;font-size:14px}dt{font-weight:700;color:var(--sub);font-size:12.5px;margin-top:6px}dd{margin:2px 0 0;white-space:pre-wrap}
.chips{display:flex;gap:6px;flex-wrap:wrap;margin:10px 0 8px}.chips label{cursor:pointer;font-size:13px;border:1px solid var(--line);border-radius:999px;padding:4px 12px}
.chips input{display:none}.chips label:has(input:checked){border-color:var(--acc);background:var(--acc-soft);color:var(--acc);font-weight:800}
textarea{width:100%;min-height:56px;font:14px/1.5 inherit;font-family:inherit;color:var(--ink);background:var(--soft);border:1px solid var(--line);border-radius:10px;padding:8px 10px}
table{width:100%;border-collapse:collapse;font-size:14px}td,th{text-align:left;padding:8px;border-bottom:1px solid var(--line);vertical-align:top}th{color:var(--sub);font-size:13px}
.bar{position:sticky;bottom:0;margin-top:20px;background:var(--card);border:1px solid var(--acc);border-radius:16px;padding:12px 16px}
button{font:inherit;font-weight:700;border:0;border-radius:10px;padding:9px 16px;cursor:pointer;background:var(--acc);color:#fff}
#out{display:none;margin-top:10px}.msg{font-size:13px;color:var(--sub);margin-left:8px}.ok{color:var(--ok);font-weight:700}
"""

JS = r"""
const KEY='taskforce-human-board';const saved=JSON.parse(localStorage.getItem(KEY)||'{}');
document.querySelectorAll('[data-t]').forEach(b=>{const s=saved[b.dataset.t]||{};
 b.querySelectorAll('input').forEach(r=>{if(r.value===s.c)r.checked=true;r.onchange=save});
 const ta=b.querySelector('textarea');if(s.x)ta.value=s.x;ta.oninput=save;});
function collect(){const o={};document.querySelectorAll('[data-t]').forEach(b=>{const r=b.querySelector('input:checked'),x=b.querySelector('textarea').value.trim();if(r||x)o[b.dataset.t]={c:r?r.value:'',x:x}});return o}
function save(){localStorage.setItem(KEY,JSON.stringify(collect()))}
async function copyAll(){const a=collect(),ids=Object.keys(a),out=document.getElementById('out'),msg=document.getElementById('msg');
 if(!ids.length){msg.textContent='입력한 답이 없어요.';return}
 const t='결정 보드 답변\n'+ids.map(i=>`- ${i} | ${a[i].c||'코멘트'} | ${a[i].x.replace(/\n+/g,' / ')}`).join('\n');
 out.style.display='block';out.value=t;try{await navigator.clipboard.writeText(t);msg.textContent='복사했어요. 대화에 붙여 넣어 주세요.'}catch(_){out.select();msg.textContent='아래 칸을 복사해 주세요.'}}
"""


def _e(x):
    return html.escape(str(x if x is not None else ""))


def _ts(v):
    return time.strftime("%m-%d %H:%M", time.localtime(v)) if v else ""


def render(engine, title="taskforce 결정 보드"):
    db = engine.store.db
    pend = [engine.store.ticket_full(r["id"]) for r in db.execute(
        "SELECT id FROM tickets WHERE to_addr IN ('@up','@up:AU') AND status IN ('todo','doing') "
        "ORDER BY priority, created_at")]
    mine = [dict(r) for r in db.execute(
        "SELECT id, body, status, result, created_at FROM tickets WHERE from_addr='@outer' "
        "ORDER BY created_at DESC LIMIT 20")]
    done = [dict(r) for r in db.execute(
        "SELECT id, kind, body, result, updated_at FROM tickets WHERE to_addr IN ('@up','@up:AU') "
        "AND status NOT IN ('todo','doing') ORDER BY updated_at DESC LIMIT 30")]
    cards = []
    for t in pend:
        b = t["body"] or {}
        choices = CHOICES_DECISION if t["kind"] == "decision" else CHOICES_REPORT
        fields = [("질문", b.get("question")), ("추천", b.get("recommendation")), ("근거", b.get("reasons")),
                  ("선택지", "\n".join(map(str, b.get("options") or [])) or None), ("모듈", b.get("module")),
                  ("요약", b.get("summary"))]
        dl = "".join(f"<dt>{k}</dt><dd>{_e(v)}</dd>" for k, v in fields if v)
        via = "AU 직통" if t["to_addr"] == "@up:AU" else t["from_addr"]
        chips = "".join(f'<label><input type="radio" name="c-{t["id"]}" value="{c}">{c}</label>' for c in choices)
        cards.append(f'<div class="card" data-t="{t["id"]}"><div class="hd"><span class="id">{t["id"]}</span>'
                     f'<span class="tag">{_e(t["kind"])}</span><span class="tag">{_e(t["priority"])}</span>'
                     f'<span class="tt">{_e(via)}</span><span class="lead" style="font-size:12px">{_ts(t["created_at"])}</span></div>'
                     f'<dl>{dl}</dl><div class="chips">{chips}</div>'
                     f'<textarea placeholder="결과·조건·코멘트"></textarea></div>')
    mine_rows = "".join(
        f'<tr><td>{r["id"]}</td><td>{_e(json.loads(r["body"]).get("text"))}</td><td>{_e(r["status"])}</td>'
        f'<td>{_e(r["result"])}</td></tr>' for r in mine)
    done_rows = "".join(
        f'<tr><td>{r["id"]}</td><td>{_e(r["kind"])}</td>'
        f'<td>{_e(json.loads(r["body"]).get("question") or json.loads(r["body"]).get("summary"))}</td>'
        f'<td>{_e(r["result"])}</td></tr>' for r in done)
    return f"""<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(title)}</title><style>{CSS}</style></head><body><div class="wrap">
<span class="tag">{_e(engine.cfg['layer'])} · 사람 창구</span><span class="tag">{time.strftime('%Y-%m-%d %H:%M')}</span>
<h1>{_e(title)}</h1><p class="lead">플랫폼 Leader(와 AU 직통)가 올린 결정 요청과 보고예요. 답을 고르고 코멘트를 적은 뒤 '답변 모아 복사'로 붙여 넣어 주세요 — 그 티켓이 처리되고 기다리던 일이 풀려요.</p>
<section><h2>대기 ({len(pend)})</h2>{''.join(cards) or '<p class="lead">대기 중인 것이 없어요.</p>'}</section>
<section><h2>내가 맡긴 일</h2><table><tr><th>티켓</th><th>지시</th><th>상태</th><th>결과</th></tr>{mine_rows}</table></section>
<section><h2>처리됨</h2><table><tr><th>티켓</th><th>종류</th><th>내용</th><th>답</th></tr>{done_rows}</table></section>
<div class="bar"><button onclick="copyAll()">답변 모아 복사</button><span class="msg" id="msg">입력은 이 브라우저에 저장돼요.</span>
<textarea id="out" readonly></textarea></div></div><script>{JS}</script></body></html>"""


_LINE = re.compile(r"^\s*-\s*([A-Z][A-Z0-9]*-\d+)\s*\|\s*([^|]*?)\s*\|\s*(.*)$")


def apply(engine, text):
    """붙여 넣은 답변을 처리한다. 결과 목록을 돌려준다."""
    out = []
    for line in text.splitlines():
        m = _LINE.match(line)
        if not m:
            continue
        tid, choice, note = m.group(1), m.group(2), m.group(3).strip()
        t = engine.store.ticket(tid)
        if not t or t["to_addr"] not in ("@up", "@up:AU"):
            out.append((tid, "건너뜀", "사람에게 온 티켓이 아니에요"))
            continue
        if t["status"] not in ("todo", "doing"):
            out.append((tid, "건너뜀", f"이미 {t['status']}"))
            continue
        if choice == "보류":
            with engine.store.tx():
                engine.store.add_log(tid, "human_note", {"choice": "보류", "note": note})
            out.append((tid, "보류", "코멘트만 기록"))
            continue
        result = f"{choice} — {note}" if note else choice
        engine.done("@outer", tid, result)
        if t["kind"] == "report" and note and engine._mod(engine.cfg["leader"]):
            # 보고에 단 코멘트는 피드백 — 원 보고를 refs로 가리키는 directive로 Leader에게(T-0062)
            fb = engine.send("@outer", engine.cfg["leader"], "directive",
                             {"text": f"[{tid} 보고에 대한 피드백] {note}", "refs": [tid]}, refs=[tid])
            out.append((tid, choice, f"처리 + 피드백 {fb}"))
            continue
        out.append((tid, choice, "처리"))
    return out
