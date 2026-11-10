"""대시보드 화면 배치(issue #74) — 휴대폰 폭에서 가로 넘침이 없고, 보고서 마크다운이 그려지고, inbox가 접혀 있다.

마크다운 변환(dashboard.md)은 그대로 시험하고, 화면 배치는 헤드리스 크롬이 있을 때만 실제로 그려 본다
(없으면 건너뜀 — 엔진은 크롬이 필요 없다). 크롬 시험의 데이터는 실제 tftf처럼 긴 보고서 12건이다.
"""
import functools
import html
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from taskforce import dashboard
from taskforce.dashboard import Dashboard, md

from helpers import module, project

CHROME = next((p for p in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                           shutil.which("google-chrome") or "", shutil.which("chromium") or "",
                           shutil.which("chromium-browser") or "") if p and os.access(p, os.X_OK)), None)

REPORT = """## 1. 한 일
- T-000021·T-000024·T-000025·T-000027·T-000031·T-000032·T-000033 처리
- 경로 /Users/stella/workspace/tftf/.taskforce/homes/DV/work/wt/issue-74/taskforce/dashboard.py 수정

## 2. 수치
| 모듈 | 처리 | 실패 | 비고 |
|---|---:|---:|---|
| /DV | 12 | 0 | https://github.com/vulpeszerda/taskforce-engine/pull/7777777777777777777777 |
| /AU | 3 | 1 | 감사_결과_F1_F2_F3_F4_F5_F6_F7_F8_F9_F10_F11_F12_F13_F14_F15_F16_F17_F18 |

```
tf install builds/EW --upgrade --approval T-000123 --very-long-flag-name-that-does-not-wrap=aaaaaaaaaaaaaaaaaaaa
```
""" + "\n".join(f"- 세부 항목 {i}: 같은 줄이 여러 번 이어지는 긴 보고서 본문" for i in range(30))


class Markdown(unittest.TestCase):
    def test_blocks(self):
        h = md("## 제목\n본문 **굵게** `코드`\n\n- 하나\n- 둘\n\n1. 첫째\n2. 둘째\n\n"
               "| a | b |\n|---|:-:|\n| 1 | 2 |\n\n```\nx < y\n```")
        self.assertIn("<h4>제목</h4>", h)
        self.assertIn("<b>굵게</b>", h)
        self.assertIn("<code>코드</code>", h)
        self.assertIn("<ul><li>하나</li><li>둘</li></ul>", h)
        self.assertIn("<ol><li>첫째</li><li>둘째</li></ol>", h)
        self.assertIn("<table><thead><tr><th>a</th><th>b</th></tr></thead><tbody><tr><td>1</td><td>2</td></tr></tbody></table>", h)
        self.assertIn('<div class="tbl">', h)  # 표는 그 안에서만 가로 스크롤
        self.assertIn("<pre><code>x &lt; y</code></pre>", h)

    def test_escapes_html(self):
        h = md("<script>alert(1)</script>\n| <img src=x> | b |\n|---|---|\n| `<i>` | **<b>** |")
        self.assertNotIn("<script>", h)
        self.assertNotIn("<img", h)
        self.assertNotIn("<i>", h)
        self.assertIn("&lt;script&gt;", h)

    def test_plain_text_kept(self):
        self.assertEqual(md("한 줄\n둘째 줄"), "<p>한 줄<br>둘째 줄</p>")
        self.assertEqual(md(""), "")
        self.assertIn("| 표 아님", md("| 표 아님"))  # 구분 줄이 없으면 표로 보지 않는다


@unittest.skipUnless(CHROME, "헤드리스 크롬이 없어 화면 배치 시험을 건너뜀")
class Layout(unittest.TestCase):
    PROBE = ("<script>setTimeout(()=>parent.postMessage({sw:document.documentElement.scrollWidth,"
             "html:document.body.innerHTML},'*'),1500)</script></body>")

    @classmethod
    def setUpClass(cls):
        cls.dir, e = project()
        e.register(module(cls.dir, "Leader", ["directive", "decision", "report"])[1])
        e.register(module(cls.dir, "DV", ["ops"])[1])
        for i in range(12):
            e.send("/Leader", "@up", "report", {"summary": f"보고 {i}번째 — 10-28 오전 진행 정리\n\n" + REPORT})
        e.send("/Leader", "@up", "decision", {"question": "tf issue #74 판정(진행/보류/거절)",
                                               "recommendation": "진행 — 화면 배치와 마크다운만", "reasons": REPORT})
        for i in range(5):
            t = e.send("/Leader", "/DV", "ops", {"action": "조사 T-000021·T-000024·T-000025·T-000027·T-000031" * 2})
            if i < 2:
                e.take("/DV", t)
                e.progress("/DV", t, "아주긴진행상태문자열" * 12)
        e.send("@outer", "/Leader", "directive", {"text": "https://example.com/" + "a" * 120})
        cls.d = Dashboard(e, port=0, events_wait=0.2)
        threading.Thread(target=cls.d.serve_forever, daemon=True).start()
        cls.out = tempfile.mkdtemp(prefix="tf-shot-")
        # iframe을 감싸는 페이지는 따로 http로 연다(file://에서는 127.0.0.1을 iframe으로 못 띄운다)
        quiet = type("Q", (SimpleHTTPRequestHandler,), {"log_message": lambda *a: None})
        cls.files = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(quiet, directory=cls.out))
        threading.Thread(target=cls.files.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        for s in (cls.d, cls.files):
            s.shutdown()
            s.server_close()

    def render(self, width, shot=None, height=1600):
        """폭 width로 그린 대시보드의 (scrollWidth, 그려진 HTML).
        헤드리스 크롬 창은 500px보다 좁아지지 않아서, 그 폭의 iframe 안에 띄우고 결과를 postMessage로 받는다."""
        wrap = os.path.join(self.out, f"wrap-{width}.html")
        with open(wrap, "w") as f:
            f.write(f'<body style="margin:0"><iframe src="{self.d.url}" style="width:{width}px;height:{height}px;border:0">'
                    "</iframe><textarea id=o></textarea><script>addEventListener('message',e=>{"
                    "document.body.dataset.sw=e.data.sw;document.getElementById('o').textContent=e.data.html})</script>")
        args = [CHROME, "--headless=new", "--disable-gpu", "--no-first-run", "--hide-scrollbars",
                f"--window-size={max(width, 500)},{height}", "--virtual-time-budget=4000"]
        args += [f"--screenshot={shot}"] if shot else ["--dump-dom"]
        # 실시간 구독(live)은 끝없이 요청을 이어 가 헤드리스 크롬이 끝나지 않으므로 뺀다 — 처음 한 번 그린 화면을 잰다
        page = dashboard.PAGE.replace("</body>", self.PROBE).replace("refresh();live();setInterval(refresh,15000);", "refresh();")
        if shot:  # 캡처에는 첫 카드를 펼쳐 마크다운이 그려진 모습도 담는다
            page = page.replace("renderInbox(d.inbox);", "renderInbox(d.inbox);"
                                "document.querySelector('details.card').open=true;")
        send_header = dashboard._Handler.send_header
        frameable = lambda h, k, v: None if k == "X-Frame-Options" else send_header(h, k, v)  # noqa: E731
        with mock.patch.object(dashboard, "PAGE", page), mock.patch.object(dashboard._Handler, "send_header", frameable):
            url = f"http://127.0.0.1:{self.files.server_address[1]}/{os.path.basename(wrap)}"
            # 전체 테스트처럼 부하가 클 때 크롬이 가끔 멈춰 끝나지 않는다 — 새 프로필로 한 번만 다시 띄운다(issue #349)
            for attempt in (1, 2):
                try:
                    r = subprocess.run(args + [f"--user-data-dir={tempfile.mkdtemp(prefix='tf-chrome-')}", url],
                                       capture_output=True, text=True, timeout=90)
                    break
                except subprocess.TimeoutExpired:
                    if attempt == 2:
                        raise
        sw = re.search(r'data-sw="(\d+)"', r.stdout)
        o = re.search(r"<textarea id=\"o\">(.*)</textarea>", r.stdout, re.S)
        return (int(sw.group(1)) if sw else None), (html.unescape(o.group(1)) if o else "")

    def test_phone_no_horizontal_scroll(self):
        sw, dom = self.render(390)
        self.assertIsNotNone(sw, "화면이 그려지지 않았어요")
        self.assertLessEqual(sw, 390)
        # 마크다운이 그려지고(표·제목), inbox 카드는 접혀 있다
        self.assertIn("<table>", dom)
        self.assertIn("<h4>1. 한 일</h4>", dom)
        self.assertNotIn("## 1. 한 일", dom)
        self.assertEqual(len(re.findall(r'<details class="card" data-id="(?:[A-Za-z0-9_-]+\.)?[A-Z]', dom)), 13)  # 접힘(open 없음, issue #326)
        self.assertRegex(dom, r'<span class="tt ttl">보고 \d+번째 — 10-28 오전 진행 정리</span>')  # 제목을 크게(issue #105)
        # 위쪽 요약 줄
        self.assertRegex(dom, r"사람 대기 <b>13</b>")
        self.assertRegex(dom, r"처리 중 <b>2</b>")

    def test_desktop_no_horizontal_scroll(self):
        sw, dom = self.render(1280)
        self.assertIsNotNone(sw)
        self.assertLessEqual(sw, 1280)

    @unittest.skipUnless(os.environ.get("TF_SHOT_DIR"), "캡처는 TF_SHOT_DIR을 줄 때만")
    def test_screenshots(self):
        os.makedirs(os.environ["TF_SHOT_DIR"], exist_ok=True)
        for w in (390, 1280):
            self.render(w, os.path.join(os.environ["TF_SHOT_DIR"], f"dashboard-{w}.png"), height=2400)


if __name__ == "__main__":
    unittest.main()
