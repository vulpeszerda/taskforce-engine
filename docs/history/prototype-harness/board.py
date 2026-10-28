#!/usr/bin/env python3
"""결정 보드 생성기 — tickets/에서 사람 inbox의 approval 티켓을 모아 docs/html/decisions.html을 만든다.

보드는 정적 HTML이라 서버로 쓰지 못한다. 대신 티켓마다 답(채택/수정 채택/기각/보류 + 코멘트)을 입력하면
'답변 모아 복사'가 정해진 형식의 텍스트를 만들고, 사람이 그걸 대화에 붙여 넣으면 Leader(개발 세션)가
티켓에 결과로 기록한다. 실제 플랫폼에서는 이 자리가 사람 창구(D10)가 티켓 API에 직접 쓰는 곳이다.

사용: python3 harness/board.py [--note "머리말"] [--preview T-0061,T-0073]
  --preview  지정한 처리된 티켓을 대기처럼 보여 준다(화면 확인용, 파일에는 쓰지 않고 /tmp에 쓴다)
"""
import argparse
import datetime
import glob
import html
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
e = html.escape

EXTRA_CSS = """
  .ans{margin-top:12px;border-top:1px dashed var(--line);padding-top:10px}
  .chips{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px}
  .chips label{cursor:pointer;font-size:13px;border:1px solid var(--line);border-radius:999px;padding:4px 12px;user-select:none}
  .chips input{display:none}
  .chips input:checked+span{font-weight:800;color:var(--prod)}
  .chips label:has(input:checked){border-color:var(--prod);background:var(--prod-soft)}
  textarea{width:100%;min-height:60px;font:14px/1.5 inherit;font-family:inherit;color:var(--ink);background:var(--soft);
    border:1px solid var(--line);border-radius:10px;padding:8px 10px;resize:vertical}
  .bar{position:sticky;bottom:0;margin-top:22px;background:var(--card);border:1px solid var(--prod);border-radius:16px;
    padding:14px 18px;box-shadow:0 -4px 20px rgba(0,0,0,.15)}
  .bar .row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
  .bar button{font:inherit;font-weight:700;border:0;border-radius:10px;padding:9px 16px;cursor:pointer;
    background:var(--prod);color:#fff}
  .bar button.sub{background:var(--soft);color:var(--ink);border:1px solid var(--line)}
  .bar .msg{font-size:13px;color:var(--sub)}
  #out{margin-top:10px;min-height:90px;display:none}
  .lrow textarea{min-height:38px;margin-top:6px}
"""

SCRIPT = r"""
<script>
const KEY='taskforce-board-v1';
const saved=JSON.parse(localStorage.getItem(KEY)||'{}');
document.querySelectorAll('[data-t]').forEach(box=>{
  const id=box.dataset.t, s=saved[id]||{};
  box.querySelectorAll('input[type=radio]').forEach(r=>{ if(r.value===s.choice) r.checked=true; r.onchange=save; });
  const ta=box.querySelector('textarea'); if(s.text) ta.value=s.text; ta.oninput=save;
});
function collect(){
  const out={};
  document.querySelectorAll('[data-t]').forEach(box=>{
    const id=box.dataset.t, r=box.querySelector('input[type=radio]:checked'), t=box.querySelector('textarea').value.trim();
    if(r||t) out[id]={choice:r?r.value:'', text:t};
  });
  return out;
}
function save(){ localStorage.setItem(KEY, JSON.stringify(collect())); }
function build(){
  const a=collect(), ids=Object.keys(a);
  if(!ids.length) return '';
  const lines=ids.map(id=>`- ${id} | ${a[id].choice||'코멘트'} | ${a[id].text.replace(/\n+/g,' / ')}`);
  return '결정 보드 답변\n'+lines.join('\n');
}
async function copyAll(){
  const txt=build(), out=document.getElementById('out'), msg=document.getElementById('msg');
  if(!txt){ msg.textContent='입력한 답이 없어요.'; return; }
  out.style.display='block'; out.value=txt;
  try{ await navigator.clipboard.writeText(txt); msg.textContent='복사했어요. 대화에 붙여 넣어 주세요.'; }
  catch(_){ out.select(); msg.textContent='아래 칸을 길게 눌러 복사해 주세요.'; }
}
function clearAll(){
  if(!confirm('입력한 답을 모두 지울까요?')) return;
  localStorage.removeItem(KEY); location.reload();
}
</script>
"""


def load(path):
    d = {}
    for line in open(path, encoding="utf-8").read().split("---")[1].strip().splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            d[k.strip()] = v.strip()
    return d


def title(t):
    return re.sub(r"^\[결정\]\s*", "", t["title"])


def pending_card(t):
    items = "".join(
        f"<li>{re.sub(r'^추천:', '<b class=rec>추천:</b>', e(p))}</li>" for p in t["ask"].split(" / ")
    )
    chips = "".join(
        f'<label><input type="radio" name="c-{t["id"]}" value="{c}"><span>{c}</span></label>'
        for c in ("채택", "수정 채택", "기각", "보류")
    )
    return (
        f'<div class="dec" data-t="{t["id"]}"><div class="hd"><span class="id">{t["id"]}</span>'
        f'<span class="badge {t["priority"].lower()}">{t["priority"]}</span><span class="tt">{e(title(t))}</span></div>'
        f"<ul>{items}</ul>"
        f'<div class="ans"><div class="chips">{chips}</div>'
        f'<textarea placeholder="결과·조건·코멘트 (수정 채택이면 어떻게 고칠지)"></textarea></div></div>'
    )


def leader_row(t):
    return (
        f'<tr><td>{t["id"]}</td><td>{e(title(t))}</td><td>{e(t["result"].replace("dropped: ", ""))}'
        f'<div class="lrow" data-t="{t["id"]}"><div class="chips">'
        f'<label><input type="radio" name="c-{t["id"]}" value="번복"><span>번복</span></label></div>'
        f'<textarea placeholder="번복하거나 코멘트를 남기려면"></textarea></div></td></tr>'
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--note", default="")
    ap.add_argument("--preview", default="")
    a = ap.parse_args()
    preview = set(filter(None, a.preview.split(",")))

    ts = [load(p) for p in sorted(glob.glob(os.path.join(ROOT, "tickets", "T-*.md")))]
    appr = [t for t in ts if t.get("type") == "approval" and t.get("assignee") == "사람"]
    pend = sorted(
        [t for t in appr if t["status"] in ("todo", "doing") or t["id"] in preview],
        key=lambda t: (t["priority"], t["id"]),
    )
    leader = [t for t in appr if t["status"] == "dropped" and "Leader" in t["result"].split("—")[0] and t not in pend]
    done = [t for t in appr if t["status"] in ("done", "dropped") and t not in leader and t not in pend]

    head = open(os.path.join(ROOT, "harness", "board_head.html"), encoding="utf-8").read()
    pend_html = "".join(pending_card(t) for t in pend) or (
        '<p class="lead" style="color:var(--sub)">대기 중인 결정이 없어요. 새 결정이 생기면 여기에 올라와요.</p>'
    )
    note = a.note or "대기 중인 결정에 답을 고르고 코멘트를 적은 뒤 아래 '답변 모아 복사'를 눌러 대화에 붙여 넣어 주세요. Leader가 티켓마다 결과로 기록해요."
    body = [
        head + EXTRA_CSS + '</style></head><body><div class="wrap">',
        f'<header><span class="tag">taskforce · 사람 inbox</span><span class="tag">대기 {len(pend)} · Leader 처리 {len(leader)} · 처리 {len(done)}</span>'
        f'<span class="tag">{datetime.date.today().isoformat()}</span>',
        f"<h1>결정 대기 보드</h1><p>{e(note)}</p></header>",
        f"<section><h2>대기 ({len(pend)})</h2>{pend_html}</section>",
        f'<section><h2>Leader 직접 결정 ({len(leader)}) — 번복 가능</h2><table><tr><th>티켓</th><th>건</th><th>Leader 결정</th></tr>'
        + "".join(leader_row(t) for t in leader) + "</table></section>",
        f'<section><h2>처리됨 ({len(done)})</h2><table><tr><th>티켓</th><th>결정</th><th>결과</th></tr>'
        + "".join(f'<tr><td>{t["id"]}</td><td>{e(title(t))}</td><td>{e(t["result"])}</td></tr>' for t in done)
        + "</table></section>",
        '<div class="bar"><div class="row"><button onclick="copyAll()">답변 모아 복사</button>'
        '<button class="sub" onclick="clearAll()">입력 지우기</button><span class="msg" id="msg">'
        "입력은 이 브라우저에 저장돼요.</span></div><textarea id=\"out\" readonly></textarea></div>",
        "<footer>taskforce · harness/board.py가 tickets/에서 생성</footer></div>" + SCRIPT + "</body></html>",
    ]
    dest = "/tmp/decisions-preview.html" if preview else os.path.join(ROOT, "docs", "html", "decisions.html")
    open(dest, "w", encoding="utf-8").write("\n".join(body))
    print(json.dumps({"out": dest, "pending": len(pend), "leader": len(leader), "done": len(done)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
