"""대시보드 허브(issue #49) — 여러 tf 인스턴스의 대시보드를 한 주소에서, 로그인해서 쓰게 한다.

    taskforce hub serve [--port 8700] [--host 127.0.0.1]     # 허브 실행
    taskforce hub add <이름> --url http://127.0.0.1:8787     # 인스턴스 등록 · remove <이름> · list
    taskforce hub passwd [--stdin]                           # 로그인 비밀번호(설정 파일에는 해시만)
    taskforce hub cf-email add|remove <이메일>               # (선택) Cloudflare Access 이메일 허용 목록

허브는 로그인·목록·전달만 한다. 인스턴스마다 tf 버전이 다를 수 있으니 DB를 직접 열지 않고, 각 인스턴스가 자기 tf로 띄운
대시보드(`taskforce dashboard`)에 요청을 넘긴다. `/` = 인스턴스 카드(살아 있는지·사람 대기 수·처리 중 수),
`/<이름>/…` = 그 인스턴스 대시보드. 카드는 노드 목록(nodes.py, issue #78)의 도는 루트 tf와 그 안쪽 층 트리이고,
손 등록(`hub add`)은 이름이 같은 루트에 대시보드 주소를 덧붙인다(HTTP와 실시간 구독 /api/events 롱 폴링, issue #45).

지키는 것 — 대시보드에서 결정·지시를 처리할 수 있으니 허브를 거치는 길은 모두 로그인이 필요하다.
- 비밀번호는 PBKDF2-SHA256 해시만 저장한다. 세션은 메모리에만(허브를 다시 띄우면 다시 로그인).
- 세션 쿠키 tf_hub(HttpOnly·SameSite=Strict, https면 Secure). 처리 요청(POST)은 tf_csrf 쿠키 값과 같은
  X-CSRF-Token 헤더가 있어야 넘긴다(대시보드 화면이 쿠키에서 읽어 붙인다).
- 로그인 실패가 반복되면 잠시 막는다(한 곳에서 10분에 5번 → 10분, 전체 10분에 30번 → 10분).
- 비밀번호가 없으면 127.0.0.1에만 뜬다. 로그인 수단(비밀번호·Cloudflare Access)이 하나도 없으면 뜨지 않는다.
- Cloudflare Access 헤더(Cf-Access-Authenticated-User-Email)는 허브와 같은 기계(127.0.0.1)에서 온 요청일 때만 믿는다 —
  cloudflared 터널이 이 기계에서 허브로 넘기는 구성을 전제한다.
허브를 거친 처리는 그 인스턴스에서 사람(@outer)의 처리로 기록되고, 대시보드가 진행 스레드·관찰 기록에 "허브 경유"를 남긴다.
"""
import base64
import hashlib
import hmac
import html
import http.client
import ipaddress
import json
import os
import re
import secrets
import threading
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlsplit

from . import nodes

DEFAULT_PORT = 8700
SESSION_TTL = 7 * 24 * 3600
PBKDF2_ROUNDS = 260_000
FAIL_WINDOW, FAIL_PER_CLIENT, FAIL_TOTAL, BLOCK_FOR = 600, 5, 30, 600
PROXY_TIMEOUT = 45  # 대시보드의 실시간 구독(롱 폴링, 최대 30초)보다 길게
STATUS_TIMEOUT = 2
MAX_BODY = 1 << 20
_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
RESERVED = {"login", "logout", "api", "static", "favicon.ico"}
LOOPBACK = {"127.0.0.1", "::1", "localhost"}


class HubError(Exception):
    pass


def config_path(path=None):
    return path or os.environ.get("TASKFORCE_HUB_CONFIG") or os.path.expanduser("~/.config/taskforce/hub.toml")


def load(path=None):
    p = config_path(path)
    if not os.path.exists(p):
        cfg = {}
    else:
        with open(p, "rb") as f:
            cfg = tomllib.load(f)
    cfg.setdefault("auth", {})
    cfg.setdefault("instances", {})
    return cfg


def save(cfg, path=None):
    """설정 파일을 쓴다(나만 읽게 0600). 값은 JSON 문자열 표기 — TOML 기본 문자열과 같다."""
    p = config_path(path)
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    s = json.dumps
    a = cfg.get("auth", {})
    lines = ["# taskforce hub 설정 — `taskforce hub` 명령으로 고친다(issue #49)", "", "[auth]"]
    if a.get("password"):
        lines.append(f"password = {s(a['password'])}")
    lines.append(f"cf_access_emails = [{', '.join(s(x) for x in a.get('cf_access_emails', []))}]")
    for name, inst in sorted(cfg.get("instances", {}).items()):
        lines += ["", f"[instances.{name}]", f"url = {s(inst['url'])}"]
    tmp = p + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, p)


def hash_password(pw):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, PBKDF2_ROUNDS)
    b = lambda x: base64.urlsafe_b64encode(x).decode().rstrip("=")  # noqa: E731
    return f"pbkdf2_sha256${PBKDF2_ROUNDS}${b(salt)}${b(dk)}"


def check_password(pw, stored):
    try:
        algo, rounds, salt, dk = (stored or "").split("$")
        d = lambda x: base64.urlsafe_b64decode(x + "=" * (-len(x) % 4))  # noqa: E731
        if algo != "pbkdf2_sha256":
            return False
        got = hashlib.pbkdf2_hmac("sha256", pw.encode(), d(salt), int(rounds))
        return hmac.compare_digest(got, d(dk))
    except (ValueError, TypeError):
        return False


# --- 설정 바꾸기(CLI) ---
def add(name, url, path=None):
    if not _NAME.match(name) or name in RESERVED:
        raise HubError(f"이름은 영문 소문자·숫자·-·_ 40자까지예요(예약어 {sorted(RESERVED)} 제외): {name!r}")
    u = urlsplit(url)
    if u.scheme != "http" or not u.hostname or u.query or u.fragment:
        raise HubError(f"대시보드 주소는 http://호스트:포트 꼴이어야 해요: {url!r}")
    cfg = load(path)
    cfg["instances"][name] = {"url": url.rstrip("/")}
    save(cfg, path)
    return cfg["instances"][name]


def remove(name, path=None):
    cfg = load(path)
    if name not in cfg["instances"]:
        raise HubError(f"{name}은(는) 등록돼 있지 않아요")
    del cfg["instances"][name]
    save(cfg, path)


def set_password(pw, path=None):
    if len(pw) < 8:
        raise HubError("비밀번호는 8자 이상이어야 해요")
    cfg = load(path)
    cfg["auth"]["password"] = hash_password(pw)
    save(cfg, path)


def cf_email(op, email, path=None):
    cfg = load(path)
    lst = [x for x in cfg["auth"].get("cf_access_emails", []) if x.lower() != email.lower()]
    if op == "add":
        if "@" not in email:
            raise HubError(f"이메일이 아니에요: {email!r}")
        lst.append(email.lower())
    cfg["auth"]["cf_access_emails"] = lst
    save(cfg, path)
    return lst


def describe(path=None):
    cfg = load(path)
    a = cfg["auth"]
    return {"config": config_path(path), "password": bool(a.get("password")),
            "cf_access_emails": a.get("cf_access_emails", []),
            "instances": {n: i["url"] for n, i in sorted(cfg["instances"].items())}}


# --- 인스턴스 상태 ---
def _upstream(url):
    u = urlsplit(url)
    return u.hostname, u.port or 80, u.netloc, u.path.rstrip("/")


def instance_status(url):
    """대시보드 /api/summary — 없거나 응답이 없으면 alive=False."""
    host, port, netloc, base = _upstream(url)
    try:
        c = http.client.HTTPConnection(host, port, timeout=STATUS_TIMEOUT)
        c.request("GET", base + "/api/summary", headers={"Host": netloc})
        r = c.getresponse()
        data = r.read()
        c.close()
        if r.status != 200:
            return {"alive": False, "error": f"HTTP {r.status}"}
        return {"alive": True, **json.loads(data)}
    except (OSError, ValueError, http.client.HTTPException) as ex:
        return {"alive": False, "error": type(ex).__name__}


def _is_loopback(addr):
    try:
        return ipaddress.ip_address(addr).is_loopback
    except ValueError:
        return addr in LOOPBACK


class _Handler(BaseHTTPRequestHandler):
    server_version = "taskforce-hub"

    def log_message(self, fmt, *args):
        pass

    # --- 응답 ---
    def _head(self, code, ctype=None, length=None, extra=()):
        self.send_response(code)
        if ctype:
            self.send_header("Content-Type", ctype)
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in list(extra) + self._cookies:
            self.send_header(k, v)
        self.end_headers()

    def _send(self, code, payload, ctype="application/json; charset=utf-8", extra=()):
        data = payload if isinstance(payload, bytes) else \
            payload.encode() if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False).encode()
        self._head(code, ctype, len(data), extra)
        self.wfile.write(data)

    def _html(self, code, body, extra=()):
        return self._send(code, _page(body), "text/html; charset=utf-8", extra)

    def _redirect(self, to):
        return self._send(303, b"", "text/plain", [("Location", to)])

    # --- 누구인가 ---
    def _client(self):
        """로그인 실패를 세는 단위 — 같은 기계의 앞단(터널)이 넘긴 원래 주소가 있으면 그것."""
        addr = self.client_address[0]
        if _is_loopback(addr):
            fwd = self.headers.get("Cf-Connecting-IP") or (self.headers.get("X-Forwarded-For") or "").split(",")[0]
            return fwd.strip() or addr
        return addr

    def _secure(self):
        """https로 들어왔거나(앞단 표시) 바깥 이름으로 들어왔으면 쿠키에 Secure를 단다."""
        if self.server.cookie_secure is not None:
            return self.server.cookie_secure
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        return self.headers.get("X-Forwarded-Proto") == "https" or not (host in LOOPBACK or _is_loopback(host))

    def _set_session_cookies(self, token, csrf):
        sec = "; Secure" if self._secure() else ""
        age = f"; Max-Age={SESSION_TTL}"
        self._cookies += [("Set-Cookie", f"tf_hub={token}; Path=/; HttpOnly; SameSite=Strict{sec}{age}"),
                          ("Set-Cookie", f"tf_csrf={csrf}; Path=/; SameSite=Strict{sec}{age}")]

    def _cookie(self, name):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == name:
                return v
        return None

    def _session(self, cfg):
        s = self.server.session(self._cookie("tf_hub"))
        if s:
            return s
        emails = [x.lower() for x in cfg["auth"].get("cf_access_emails", [])]
        email = (self.headers.get("Cf-Access-Authenticated-User-Email") or "").strip().lower()
        if emails and email and email in emails and _is_loopback(self.client_address[0]):
            token, s = self.server.new_session(email)
            self._set_session_cookies(token, s["csrf"])
            return s
        return None

    # --- 경로 ---
    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _dispatch(self, method):
        self._cookies = []
        cfg = load(self.server.config)
        u = urlsplit(self.path)
        path = u.path
        if path == "/login":
            return self._login_form(u.query) if method == "GET" else self._login(cfg)
        s = self._session(cfg)
        if not s:
            if method == "POST" or "/api/" in path:
                return self._send(401, {"error": "로그인이 필요해요"})
            return self._redirect("/login?next=" + quote(self.path, safe=""))
        if method == "POST" and not self._csrf_ok(s):
            return self._send(403, {"error": "CSRF 토큰이 없거나 맞지 않아요 — 화면을 새로 고쳐 주세요"})
        if path == "/logout" and method == "POST":
            self.server.drop_session(self._cookie("tf_hub"))
            gone = "; Max-Age=0; Path=/; SameSite=Strict"
            return self._send(303, b"", "text/plain", [("Location", "/login"), ("Set-Cookie", "tf_hub=" + gone),
                                                       ("Set-Cookie", "tf_csrf=" + gone)])
        if path in ("/", "/index.html") and method == "GET":
            return self._html(200, _index(cfg, self.server.statuses(cfg), s))
        if path == "/api/instances" and method == "GET":
            st = self.server.statuses(cfg)
            return self._send(200, [{"name": n, "url": i["url"], **st[n]} for n, i in sorted(cfg["instances"].items())])
        name, _, rest = path.lstrip("/").partition("/")
        inst = cfg["instances"].get(name)
        if not inst:
            return self._send(404, {"error": "없는 경로예요"})
        if path == "/" + name:
            return self._redirect("/" + name + "/" + ("?" + u.query if u.query else ""))
        return self._proxy(method, name, inst["url"], "/" + rest + ("?" + u.query if u.query else ""), s)

    def _csrf_ok(self, s):
        got = self.headers.get("X-CSRF-Token") or ""
        if not got and self.headers.get("Content-Type", "").startswith("application/x-www-form-urlencoded"):
            got = self._form().get("csrf", "")  # 허브 화면의 로그아웃 폼
        return bool(got) and hmac.compare_digest(got, s["csrf"])

    def _form(self):
        if not hasattr(self, "_form_cache"):
            n = min(int(self.headers.get("Content-Length") or 0), MAX_BODY)
            q = parse_qs(self.rfile.read(n).decode("utf-8", "replace"))
            self._form_cache = {k: v[0] for k, v in q.items()}
        return self._form_cache

    # --- 로그인 ---
    def _login_form(self, query, error="", code=200):
        nxt = _safe_next(parse_qs(query).get("next", ["/"])[0])
        return self._html(code, f"""<section class="login"><h1>taskforce hub</h1><p class="sub">여러 tf 인스턴스의 대시보드를 한 곳에서</p>
<form method="post" action="/login"><input type="hidden" name="next" value="{html.escape(nxt)}">
<input type="password" name="password" placeholder="비밀번호" autocomplete="current-password" autofocus required>
<button type="submit">로그인</button></form>{f'<p class="err">{html.escape(error)}</p>' if error else ''}</section>""")

    def _login(self, cfg):
        origin = self.headers.get("Origin")
        if origin and origin != "null" and urlsplit(origin).netloc != self.headers.get("Host"):
            return self._send(403, {"error": "다른 사이트에서 보낸 로그인이에요"})
        key = self._client()
        if self.server.blocked(key):
            return self._login_form("", "로그인 실패가 많아 잠시 막았어요. 10분 뒤에 다시 해 주세요.", 429)
        f = self._form()
        stored = cfg["auth"].get("password")
        if not stored or not check_password(f.get("password", ""), stored):
            self.server.failed(key)
            return self._login_form("next=" + quote(f.get("next", "/"), safe=""), "비밀번호가 맞지 않아요.", 401)
        token, s = self.server.new_session("password")
        self._set_session_cookies(token, s["csrf"])
        return self._redirect(_safe_next(f.get("next", "/")))

    # --- 전달 ---
    def _proxy(self, method, name, url, path, s):
        host, port, netloc, base = _upstream(url)
        headers = {"Host": netloc, "X-Forwarded-Prefix": "/" + name, "X-Taskforce-Via": "hub",
                   "X-Taskforce-User": s["user"], "X-Forwarded-Proto": "https" if self._secure() else "http"}
        for h in ("Content-Type", "X-Taskforce", "Accept"):
            if self.headers.get(h):
                headers[h] = self.headers[h]
        body = None
        if method == "POST":
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                return self._send(413, {"error": "본문이 너무 커요"})
            body = self.rfile.read(n)
        try:
            c = http.client.HTTPConnection(host, port, timeout=PROXY_TIMEOUT)
            c.request(method, base + path, body=body, headers=headers)
            r = c.getresponse()
        except (OSError, http.client.HTTPException) as ex:
            return self._send(502, {"error": f"{name} 대시보드에 닿지 않아요({type(ex).__name__}) — taskforce dashboard가 떠 있는지 보세요"})
        try:
            # CSP sandbox·내려받기 표시도 넘긴다 — 첨부 HTML이 허브 출처에서 스크립트로 돌지 않게(issue #102)
            extra = [(k, r.getheader(k)) for k in ("Location", "Content-Security-Policy", "Content-Disposition")
                     if r.getheader(k)]
            self._head(r.status, r.getheader("Content-Type"), r.getheader("Content-Length"), extra)
            while chunk := r.read(65536):
                self.wfile.write(chunk)
        except OSError:
            pass  # 브라우저가 먼저 끊음
        finally:
            c.close()


def _safe_next(n):
    return n if isinstance(n, str) and n.startswith("/") and not n.startswith("//") and "\\" not in n else "/"


class Hub(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, config=None, host="127.0.0.1", port=DEFAULT_PORT, cookie_secure=None, clock=time.time):
        self.config = config_path(config)
        cfg = load(self.config)
        a = cfg["auth"]
        if not a.get("password") and not a.get("cf_access_emails"):
            raise HubError("로그인 수단이 없어요 — 먼저 `taskforce hub passwd`로 비밀번호를 정하세요")
        if not a.get("password") and not _is_loopback(host):
            raise HubError("비밀번호가 없으면 허브는 127.0.0.1에서만 떠요 — `taskforce hub passwd` 뒤에 --host를 쓰세요")
        self.cookie_secure = cookie_secure
        self.clock = clock
        self._lock = threading.Lock()
        self._sessions = {}
        self._fails = {}
        self._blocked = {}
        super().__init__((host, port), _Handler)

    @property
    def url(self):
        h, p = self.server_address[:2]
        return f"http://{h}:{p}/"

    # 세션 — 메모리에만
    def new_session(self, user):
        token = secrets.token_urlsafe(32)
        s = {"user": user, "csrf": secrets.token_urlsafe(24), "exp": self.clock() + SESSION_TTL}
        with self._lock:
            self._sessions[token] = s
        return token, s

    def session(self, token):
        if not token:
            return None
        with self._lock:
            s = self._sessions.get(token)
            if s and s["exp"] < self.clock():
                del self._sessions[token]
                s = None
        return s

    def drop_session(self, token):
        with self._lock:
            self._sessions.pop(token, None)

    # 로그인 실패 막기
    def failed(self, key):
        now = self.clock()
        with self._lock:
            for k in (key, "*"):
                lst = [t for t in self._fails.get(k, []) if t > now - FAIL_WINDOW] + [now]
                self._fails[k] = lst
                if len(lst) >= (FAIL_PER_CLIENT if k == key else FAIL_TOTAL):
                    self._blocked[k] = now + BLOCK_FOR
                    self._fails[k] = []

    def blocked(self, key):
        now = self.clock()
        with self._lock:
            return any(self._blocked.get(k, 0) > now for k in (key, "*"))

    def statuses(self, cfg):
        items = sorted(cfg["instances"].items())
        if not items:
            return {}
        with ThreadPoolExecutor(max_workers=min(8, len(items))) as ex:
            return dict(zip([n for n, _ in items], ex.map(lambda x: instance_status(x[1]["url"]), items)))


def roots(cfg, rows=None):
    """허브 카드 목록(issue #78) — 노드 목록에서 지금 도는 루트 tf. 손 등록(hub add)은 그 루트에 대시보드 주소를 덧붙인다
    (인스턴스 이름이 같은 것). [(루트 노드 또는 None, 등록 이름 또는 None)] — 루트가 없는 등록도 그대로 남긴다."""
    rows = nodes.listing() if rows is None else rows
    regs = dict(cfg["instances"])
    out = []
    for n in [x for x in rows if not x.get("parent")]:
        name = nodes.instance_of(n["id"])
        out.append((n, name if regs.pop(name, None) else None))
    return out + [(None, name) for name in sorted(regs)]


def _subtree(rows, nid, depth=1):
    return "".join(f'<div class="sub">{"&nbsp;&nbsp;" * depth}└ {html.escape(c["id"].rpartition("/")[2] or c["id"])}</div>'
                   + _subtree(rows, c["id"], depth + 1) for c in nodes.children(rows, nid))


def _index(cfg, st, s, rows=None):
    rows = nodes.listing() if rows is None else rows
    cards = []
    for node, name in roots(cfg, rows):
        if not name:  # 도는 루트지만 대시보드 주소가 없다
            cards.append(f'<div class="inst"><h2>{html.escape(node["id"])}</h2><span class="tag ok">도는 중</span>'
                         f'<div class="sub">{html.escape(node["path"])}</div>{_subtree(rows, node["id"])}'
                         f'<div class="sub">대시보드 주소 없음 — <code>taskforce hub add {html.escape(nodes.instance_of(node["id"]))} --url …</code></div></div>')
            continue
        inst = cfg["instances"][name]
        tree = f'<div class="sub">{html.escape(node["path"])}</div>{_subtree(rows, node["id"])}' if node else ""
        x = st.get(name, {})
        n = html.escape(name)
        if x.get("alive"):
            info = (f'<span class="tag ok">살아 있음</span> <b>{html.escape(str(x.get("layer", "")))}</b> 층'
                    f'<div class="nums"><div><b class="{"hot" if x.get("inbox") else ""}">{int(x.get("inbox", 0))}</b>사람 대기(UP)</div>'
                    f'<div><b>{int(x.get("doing", 0))}</b>처리 중</div></div>')
        else:
            info = f'<span class="tag bad">응답 없음</span> <span class="sub">{html.escape(str(x.get("error", "")))}</span>'
        cards.append(f'<a class="inst" href="/{n}/"><h2>{n}</h2>{info}<div class="sub">{html.escape(inst["url"])}</div>{tree}</a>')
    body = "".join(cards) or '<p class="sub">도는 tf도, 등록된 인스턴스도 없어요 — <code>taskforce hub add &lt;이름&gt; --url http://127.0.0.1:8787</code></p>'
    return f"""<header><h1>taskforce hub</h1><form method="post" action="/logout"><input type="hidden" name="csrf" value="{html.escape(s['csrf'])}">
<button class="ghost" type="submit">로그아웃</button></form></header><p class="sub">인스턴스를 누르면 그 대시보드로 가요. 30초마다 새로 고쳐요.</p>
<div class="list">{body}</div><meta http-equiv="refresh" content="30">"""


def _page(body):
    return f"""<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>taskforce hub</title><style>
:root{{--bg:#f6f6f3;--card:#fff;--ink:#1d1d1f;--sub:#62666b;--line:#e2e2dd;--acc:#2f6fed;--acc-soft:#e8f0ff;--ok:#1f8a5b;--bad:#c53030}}
@media (prefers-color-scheme: dark){{:root{{--bg:#131315;--card:#1c1c1f;--ink:#ececee;--sub:#a2a2aa;--line:#2f2f35;--acc:#7ea6ff;--acc-soft:#1c2740;--ok:#6fd3a0;--bad:#ff8a8a}}}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font:15px/1.6 -apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Noto Sans KR",sans-serif;overflow-wrap:anywhere}}
main{{max-width:880px;margin:0 auto;padding:20px 14px 60px}}h1{{font-size:22px;margin:0}}h2{{font-size:18px;margin:0 0 4px}}.sub{{color:var(--sub);font-size:13px}}
header{{display:flex;justify-content:space-between;align-items:center;gap:8px}}.list{{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:12px;margin-top:12px}}
.inst{{display:block;background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 16px;color:inherit;text-decoration:none;min-height:44px}}.inst:hover{{border-color:var(--acc)}}
.tag{{font-size:12px;padding:1px 8px;border-radius:999px;font-weight:700}}.tag.ok{{color:var(--ok);border:1px solid var(--ok)}}.tag.bad{{color:var(--bad);border:1px solid var(--bad)}}
.nums{{display:flex;gap:18px;margin:8px 0}}.nums b{{display:block;font-size:24px;line-height:1.2}}.nums b.hot{{color:var(--bad)}}.nums div{{font-size:12.5px;color:var(--sub)}}
input{{width:100%;font:inherit;padding:10px 12px;border:1px solid var(--line);border-radius:10px;background:var(--card);color:var(--ink);min-height:44px;margin:12px 0 8px}}
button{{font:inherit;font-weight:700;border:0;border-radius:10px;padding:10px 16px;background:var(--acc);color:#fff;min-height:44px;cursor:pointer;width:100%}}
button.ghost{{background:transparent;color:var(--acc);border:1px solid var(--acc);width:auto}}.login{{max-width:360px;margin:12vh auto 0;background:var(--card);border:1px solid var(--line);border-radius:14px;padding:22px}}
.err{{color:var(--bad)}}code{{font-size:13px}}
</style></head><body><main>{body}</main></body></html>"""
