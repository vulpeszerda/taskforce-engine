"""CLI 두 개.

taskforce — 엔진 운영과 사람 창구(층 0의 바깥).
  taskforce init <project> [--layer /]
  taskforce register <project> <module.toml>
  taskforce run <project> [--beat 30]
  티켓·모듈 명령은 대상 기준(issue #387) — 행위자는 바깥(@outer). 결과는 JSON, 실패는 종료 1 + stderr {"error"}.
  옵션 [--via 이름 --user 누구]는 거친 창구 기록용(issue #79). 옛 `human <project> <명령>`·`pause|resume <project> <module>`은
  새 명령의 별칭(stderr에 새 이름을 알림) — tf가 2버전 오른 뒤 없앤다.
  taskforce ticket send <project> <text|-> [--title T] [--refs T-..] [--priority P2] [--attach 파일]   # 바깥 → Leader directive(text = 마크다운 본문)
  taskforce ticket inbox <project>                                      # 최상위 @up이 바깥에 보낸 것
  taskforce ticket board|summary <project>                              # 대시보드 /api/board · /api/summary와 같은 JSON
  taskforce ticket list <project> [--to /M] [--status ..] [--before 커서] [--limit 20]   # 티켓 페이지 목록
  taskforce ticket cancel <project> <id> [reason]                       # 내가 보낸 지시 취소(doing이면 취소 요청)
  taskforce ticket pause|resume <project> <id> [--reason ..]            # 티켓(과 하위 티켓) 멈추기·다시 진행 — issue #384
  taskforce ticket edit <project> <id> [--title T] [--body MD|--body-file F] [--data JSON] [--priority P1]   # 멈춘·todo 티켓 고치기
  taskforce ticket answer <project> <id> <result> [--drop] [--attach 파일]  # 결정·보고 처리 → 기다리던 블로커가 풀림
  taskforce ticket show <project> <id>
  taskforce ticket attachment <project> <sha256:…>                      # 첨부의 name·size·mime·path(읽기 전용 원본)
  taskforce ticket note <project> <id> <text> [--attach 파일]           # 티켓 진행 스레드에 글 이어 쓰기(첨부는 그 글에)
  taskforce ticket apply <project> [file] [--attach UP-12:파일]         # '- UP-12 | 채택 | 코멘트' 줄들을 한 번에 처리(첨부는 그 답에)
  taskforce module show <project> <module>                              # 홈·실행 설정·종류별 모델·시스템 프롬프트 전문(실행 때와 같음)
  taskforce module set-model <project> <module> [<model|"">] [--backend B] [--effort E]   # agent.toml 맨 위 값 바꾸기("" = 기본) — 다음 실행부터
  taskforce module set-all <project> [--backend B] [--model M] [--effort E] [--dry-run]   # 층의 SDK 에이전트 모듈 전부 같은 값으로
  taskforce module pause|resume <project> <module> [--reason ..]        # 모듈 멈추기·다시 켜기(결과 JSON, 거절은 종료 2)
  taskforce instance pause|resume <project> [--reason ..]               # 인스턴스 전체 — 멈춘 동안 실행·타이머·자동 업그레이드
                                                                        # 없음, 다시 켜면 tf를 한 번 올린 뒤 재개(issue #448)
  taskforce dashboard <project> [--port 8787] [--base-path /x] [--allow-host H]   # 티켓 대시보드(127.0.0.1) — 보기·답하기·지시·멈춤
  taskforce hub [--config F] serve [--port 8700] [--host H] · add <이름> --url U · remove <이름> · list · passwd · cf-email add|remove <메일>
  taskforce status <project>
  taskforce nodes [--all] [--tree]                                      # 이 기계에서 도는 tf 노드(루트·안쪽 층) — issue #78
  taskforce watch <project> [--on 접두어 …] [--since-seq N]           # 엔진 사건을 한 줄(JSON)씩 계속 출력 — 순번으로 이어 받기
  taskforce logs <project> <R-…> [--stream out|err]                    # 실행 로그 전문(stdout·stderr)
  taskforce housekeep <project>                                     # 보존 정리·tickets.db 사본을 지금 바로
  taskforce restart <project> [--reason ..]                             # 도는 실행이 끝나면 엔진이 스스로 다시 뜸
  taskforce upgrade <project> [--check]                                 # tf 새 버전 확인(할 것이 있으면 종료 3) / 다시 설치·확인·재시작
  taskforce rules <project> [module]                                    # 그 모듈 기준으로 쌓은 규칙(위가 우선)
  taskforce charter <project> [module] [--pack <팩>] [--apply]          # R&R 등록본·홈(·팩) 비교 / 사람 권한으로 반영

tf — 모듈 안에서 티켓 API를 부른다(TF_API·TF_TOKEN 환경변수).
  tf next | inbox | backlog | dir | alive
  tf rules [module]                                                     # 나에게 쌓인 규칙(위가 우선) — 다른 모듈 기준은 Leader·AU만
  tf timers [module]                                                    # 엔진에 잡힌 타이머(every/cron)와 다음 실행 시각(지역)
  tf subscribe [--since-seq N] [--on 접두어 …] [--timeout 20]           # Leader·AU — seq N 다음 사건(없으면 기다림)
  tf take <id> · tf done <id> [result] [--result-file F|-] · tf drop <id> [reason] · tf show <id>   # result = 마크다운, 첫 줄은 한 문장 요약
  tf progress <id> <지금 하는 일 한 줄>                                 # doing 중인 내 티켓의 진행 상태(스레드에도 쌓임)
  tf note <id> (<글> | --text-file F|-) [--attach R]                            # 티켓 진행 스레드에 이어 쓰기(주인·보낸 쪽, 첨부는 그 글에)
  tf logs <R-…>                                                         # 실행 로그 전문(그 실행의 모듈·Leader·AU)
  tf send <to> <kind> --title T (--body MD | --body-file F|-) [--data JSON] [--blocks ID] [--after ID]… [--priority P1] [--fyi]
          [--refs A,B] [--attach R] [--deadline EPOCH]                  # --refs·--attach는 반복해도 모두 쌓인다
                                                                        # title·body 없이 data만 주면 엔진이 data에서 채운다(옛 형식)
          [--close-on-done]                                             # --blocks와 함께: 이 티켓이 done이면 그 결과로 ID를 닫음
  tf block <id> <blocker> [--close-on-done] · tf unblock <id> <blocker>
  tf await <id> [--group G] [--timeout 30m] [--then "깨어나면 할 일"] -- <명령…>   # 긴 비LLM 명령을 엔진에 맡기고 쉼(issue #330)
                                                                    # 명령 안에서 tf는 못 씀 — 티켓 대기는 tf block(issue #374)
  tf ticket pause <id> [--reason ..] · tf ticket resume <id> [--reason ..]   # 보낸 쪽·Leader·사람 — 하위 티켓까지 멈춤
  tf ticket edit <id> [--title T] [--body MD|--body-file F] [--data JSON] [--priority P1] [--refs A,B] [--attach R]
                                                                        # todo·paused만(doing은 먼저 pause), refs·첨부는 통째로 바꿈
  tf cancel <id> [reason] · tf supersede <id> [--kind K] [--title T] [--body MD] [--data JSON] [--to ADDR]
  tf attach <file> · tf fetch <ref> <out>
  tf share <file>                                                       # 첨부하고 config share 명령으로 링크({ref, url}, 없으면 url=null)
  tf pause <module> [--reason ..] · tf resume <module> [--reason ..]   # Leader만
  tf restart [reason]                                                  # 등록 담당·Leader만 — 엔진 재시작 요청
  tf engine-upgrade [--check] [--reason ..]                            # tf 새 버전 확인(등록 담당·Leader, 할 것이 있으면 종료 3)
                                                                        # / 다시 설치·확인·재시작(등록 담당만) — issue #120
  tf charter [module] [--pack <팩>]                                    # R&R(CHARTER.md) 등록본·홈(·팩) 비교와 sha256
  tf update-charter <module> --approval <T-…>                          # 등록 담당만 — Leader 승인(data.charter) 뒤 R&R 반영
  tf uninstall <module> --approval <T-…>                               # 등록 담당만 — 사람 승인 뒤 모듈을 층에서 뺌(issue #124)
"""
import argparse
import base64
import json
import os
import signal
import sys

from .client import APIError, Client
from .core import Engine, TFError


UPGRADE_PENDING = 3  # upgrade --check: 새 버전이나 넘길 팩 변경이 있다(agent.toml gates가 claude를 깨우는 신호)
# 티켓 전체(log·thread)를 돌려받는 모듈 쓰기 명령 — 출력이 실행 대화에 쌓이니 id·status만 찍는다(issue #435)
SHORT_REPLY = ("done", "drop", "cancel", "block", "unblock", "ticket")


def _print(x):
    print(json.dumps(x, ensure_ascii=False, indent=2, default=str))


def watch(engine, on=None, since_seq=None, out=None, until=None, poll=1.0):
    """엔진 사건을 한 줄(JSON)씩 계속 쓴다(issue #45). since_seq가 없으면 지금부터, 있으면 그 순번 다음부터.
    엔진 서비스와 따로 떠도 된다 — 관찰 기록 파일을 순번으로 따라 읽는다. until(callable)이 참이면 멈춘다(테스트용)."""
    out = out or sys.stdout
    cur = engine.subscribe("@outer", since_seq, on)["seq"] if since_seq is None else since_seq
    while not (until and until()):
        r = engine.subscribe("@outer", cur, on, timeout=poll)
        for ev in r["events"]:
            out.write(json.dumps(ev, ensure_ascii=False) + "\n")
        out.flush()
        cur = r["seq"]


HUMAN_ALIAS = {"tickets": ("ticket", "list"), "module": ("module", "show"), "set-model": ("module", "set-model")}


def old_alias(argv):
    """옛 명령을 새 명령으로 바꾼다(issue #387) — `human <project> [--via X --user Y] <명령> …` → `ticket <명령> <project> …`,
    `pause|resume <project> <module>` → `module pause|resume …`. 바꿨으면 stderr에 새 이름을 알린다. tf 2버전 뒤 없앤다."""
    if argv[:1] in (["pause"], ["resume"]):
        new = ["module"] + argv
    elif argv[:1] == ["human"] and len(argv) > 1:
        rest, opts = argv[2:], []
        while rest and rest[0].startswith(("--via", "--user")):
            n = 1 if "=" in rest[0] else 2
            opts, rest = opts + rest[:n], rest[n:]
        if not rest:
            return argv
        noun, verb = HUMAN_ALIAS.get(rest[0], ("ticket", rest[0]))
        new = [noun, verb, argv[1]] + opts + rest[1:]
    else:
        return argv
    print(f"알림: 옛 명령이에요 — 앞으로는 `taskforce {' '.join(new[:2])} …`를 쓰세요(옛 이름은 tf 2버전 뒤 없어져요)",
          file=sys.stderr)
    return new


def engine_main(argv=None):
    argv = old_alias(list(sys.argv[1:] if argv is None else argv))
    ap = argparse.ArgumentParser(prog="taskforce", description="taskforce 엔진")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init"); p.add_argument("project"); p.add_argument("--layer", default="/")
    p.add_argument("--profile", choices=["full", "worker"],
                   help="역할 구성(issue #331): full = Leader·AU·DV · worker = 역할 비움. 기본: 부모가 없으면 full, 있으면(TF_NODE) worker")
    p = sub.add_parser("register"); p.add_argument("project"); p.add_argument("manifest")
    p = sub.add_parser("install"); p.add_argument("project"); p.add_argument("pack"); p.add_argument("--force", action="store_true")
    p = sub.add_parser("run"); p.add_argument("project"); p.add_argument("--beat", type=float)
    p = sub.add_parser("status"); p.add_argument("project")
    p = sub.add_parser("watch"); p.add_argument("project"); p.add_argument("--on", nargs="+", default=None)
    p.add_argument("--since-seq", type=int, default=None)
    p = sub.add_parser("housekeep"); p.add_argument("project")
    p = sub.add_parser("logs"); p.add_argument("project"); p.add_argument("run")
    p.add_argument("--stream", choices=("out", "err"), default=None)
    p = sub.add_parser("restart"); p.add_argument("project"); p.add_argument("--reason", default="")
    p = sub.add_parser("upgrade"); p.add_argument("project"); p.add_argument("--check", action="store_true")
    p = sub.add_parser("rules"); p.add_argument("project"); p.add_argument("module", nargs="?")
    p = sub.add_parser("charter"); p.add_argument("project"); p.add_argument("module", nargs="?")
    p.add_argument("--apply", action="store_true")  # 홈의 CHARTER.md를 사람 권한으로 등록본에 반영
    p.add_argument("--pack")  # 팩의 CHARTER.md와 pack_hash도 본다(issue #62)
    p = sub.add_parser("dashboard"); p.add_argument("project"); p.add_argument("--port", type=int, default=8787)
    p.add_argument("--base-path", default=""); p.add_argument("--allow-host", action="append", default=[])
    p = sub.add_parser("nodes"); p.add_argument("--all", action="store_true"); p.add_argument("--tree", action="store_true")
    p = sub.add_parser("hub"); p.add_argument("--config", default=None)
    hb = p.add_subparsers(dest="hubcmd", required=True)
    q = hb.add_parser("serve"); q.add_argument("--port", type=int, default=8700); q.add_argument("--host", default="127.0.0.1")
    q = hb.add_parser("add"); q.add_argument("name"); q.add_argument("--url", required=True)
    hb.add_parser("remove").add_argument("name")
    hb.add_parser("list")
    hb.add_parser("passwd").add_argument("--stdin", action="store_true")
    q = hb.add_parser("cf-email"); q.add_argument("op", choices=("add", "remove")); q.add_argument("email")
    def verb(sp, name):  # 대상 기준 명령(issue #387): <대상> <동작> <project> … [--via 이름 --user 누구]
        q = sp.add_parser(name); q.add_argument("project")
        q.add_argument("--via", default=None); q.add_argument("--user", default="")  # 거친 창구·누가(issue #79)
        return q
    ts = sub.add_parser("ticket").add_subparsers(dest="hcmd", required=True)
    q = verb(ts, "send"); q.add_argument("text"); q.add_argument("--refs", default=""); q.add_argument("--priority")
    q.add_argument("--title")  # 한 줄 요약(없으면 text 첫 줄) — issue #105
    q.add_argument("--attach", action="append", default=[], help=ATTACH)  # issue #143
    for n in ("inbox", "board", "summary"):
        verb(ts, n)
    q = verb(ts, "list"); q.add_argument("--to"); q.add_argument("--before")  # 페이지 목록(issue #87)
    q.add_argument("--status", nargs="+", action="extend"); q.add_argument("--limit", type=int, default=20)
    q = verb(ts, "cancel"); q.add_argument("id"); q.add_argument("reason", nargs="?", default="")
    for n in ("pause", "resume"):  # 티켓 멈추기·다시 진행(issue #384)
        q = verb(ts, n); q.add_argument("id"); q.add_argument("--reason", default="")
    q = verb(ts, "edit"); q.add_argument("id"); text_args(q); q.add_argument("--priority")
    q = verb(ts, "answer"); q.add_argument("id"); q.add_argument("result"); q.add_argument("--drop", action="store_true")
    q.add_argument("--attach", action="append", default=[], help=ATTACH)
    verb(ts, "show").add_argument("id")
    verb(ts, "attachment").add_argument("ref")  # 이름·크기·MIME·저장 경로(issue #143)
    q = verb(ts, "note"); q.add_argument("id"); q.add_argument("text")
    q.add_argument("--attach", action="append", default=[], help=ATTACH)  # issue #292
    q = verb(ts, "apply"); q.add_argument("file", nargs="?", default="-")
    q.add_argument("--attach", action="append", default=[],
                   help="<티켓>:<파일 또는 sha256:해시> — 그 티켓 답의 결과에(보류면 스레드 note에) 붙인다. 반복 가능(issue #450)")
    ms = sub.add_parser("module").add_subparsers(dest="mcmd", required=True)
    verb(ms, "show").add_argument("module")  # 설정·시스템 프롬프트 전문(issue #382)
    q = verb(ms, "set-model"); q.add_argument("module"); q.add_argument("model", nargs="?")  # ""면 기본으로(issue #382)
    q.add_argument("--backend"); q.add_argument("--effort")  # issue #432 — 안 주면 그대로
    q = verb(ms, "set-all"); q.add_argument("--model"); q.add_argument("--backend"); q.add_argument("--effort")
    q.add_argument("--dry-run", action="store_true")  # 층의 SDK 에이전트 모듈 전부(issue #432)
    for n in ("pause", "resume"):
        q = verb(ms, n); q.add_argument("module"); q.add_argument("--reason", default="")
    ins = sub.add_parser("instance").add_subparsers(dest="icmd", required=True)  # 인스턴스 전체(issue #448)
    for n in ("pause", "resume"):
        verb(ins, n).add_argument("--reason", default="")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "init":
            Engine.init(a.project, a.layer, rules=True, profile=a.profile)
            print(f"초기화했어요: {a.project}/.taskforce")
        elif a.cmd == "register":
            print(Engine(a.project).register(a.manifest))
        elif a.cmd == "install":
            print(Engine(a.project).install(a.pack, force=a.force))
        elif a.cmd == "housekeep":
            _print(Engine(a.project).housekeep(force=True))
        elif a.cmd == "logs":
            r = Engine(a.project).run_logs("@outer", a.run)
            if a.stream:
                sys.stdout.write(r["stdout" if a.stream == "out" else "stderr"])
            else:
                print(f"# {r['run']} /{r['module']} · {r['status']} · 종료 코드 {r['exit_code']}"
                      + (" · 앞부분 잘림" if r["truncated"] else ""))
                print("## stdout\n" + r["stdout"].rstrip("\n"))
                print("## stderr\n" + r["stderr"].rstrip("\n"))
        elif a.cmd == "module" and a.mcmd in ("pause", "resume"):
            _print(getattr(Engine(a.project), a.mcmd)("@outer", a.module, a.reason))
        elif a.cmd == "instance":
            _print(getattr(Engine(a.project), a.icmd + "_instance")("@outer", a.reason))
        elif a.cmd == "restart":
            _print(Engine(a.project).request_restart("@outer", a.reason))
        elif a.cmd == "upgrade":
            e = Engine(a.project)
            r = e.upgrade_check("@outer") if a.check else e.upgrade("@outer")
            _print(r)
            return UPGRADE_PENDING if a.check and r["pending"] else 0
        elif a.cmd == "rules":
            print(Engine(a.project).rules("/" + a.module.lstrip("/") if a.module else None)["text"] or "(규칙 없음)")
        elif a.cmd == "charter":
            e = Engine(a.project)
            if a.apply and not a.module:
                raise TFError("--apply에는 모듈 ID가 있어야 해요")
            _print(e.update_charter("@outer", a.module, None) if a.apply else e.charter(a.module, pack=a.pack))
        elif a.cmd == "run":
            from .server import Service
            e = Engine(a.project)
            e.auto_upgrade = True  # [upgrade] cron 주기 확인(issue #122)
            if Service(e).serve(beat=a.beat):
                # 재시작 요청(issue #33) — 같은 명령으로 자기 자신을 다시 실행한다(pid 그대로, 감시자 없이도 동작)
                # 업그레이드 재시작이면 먼저 새 설치본을 시험하고, 안 되면 이 코드가 되돌린 뒤 다시 뜬다(issue #122)
                e.upgrade_switch()
                sys.stdout.flush()
                sys.stderr.flush()
                os.execv(sys.executable, [sys.executable] + sys.orig_argv[1:])
        elif a.cmd == "status":
            e = Engine(a.project)
            rows = e.store.db.execute("SELECT to_addr, status, COUNT(*) n FROM tickets GROUP BY to_addr, status").fetchall()
            _print({"modules": [m["address"] for m in e.directory()], "tickets": [dict(r) for r in rows]})
        elif a.cmd == "watch":
            try:
                watch(Engine(a.project), a.on, a.since_seq)
            except (KeyboardInterrupt, BrokenPipeError):
                pass
        elif a.cmd == "dashboard":
            from .dashboard import Dashboard
            try:
                d = Dashboard(Engine(a.project), a.port, base_path=a.base_path, allow_hosts=a.allow_host)
            except ValueError as ex:
                raise TFError(str(ex))
            print(f"대시보드: {d.url} (끄려면 Ctrl-C)", flush=True)
            try:
                d.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                d.server_close()
        elif a.cmd == "nodes":
            from . import nodes
            rows = nodes.listing(a.all)
            if a.tree:
                print("\n".join(nodes.tree_lines(rows)) or "(도는 노드 없음)")
            else:
                _print(rows)
        elif a.cmd == "hub":
            return hub_main(a)
        elif a.cmd in ("ticket", "module"):
            return ticket_main(a)
    except TFError as ex:
        print(f"거절: {ex}", file=sys.stderr)
        return 2
    return 0


def ticket_main(a):
    """taskforce ticket·module — 바깥(@outer) 창구. 다른 프로그램이 부를 수 있게(issue #79) 성공하면 stdout에 JSON 하나,
    실패하면 종료 코드 1과 stderr에 {"error": "…"}. --via가 있으면 처리한 티켓·관찰 기록에 "<via> 경유"를 남긴다."""
    from . import dashboard
    try:
        e = Engine(a.project)
        via = (lambda action, r: dashboard.record_via(e, a.via, a.user, action, r)) if a.via else (lambda *_: None)

        def attach_refs(xs):
            """--attach 값: sha256:<해시>는 그대로, 파일 경로는 올려서 그 참조로 — 모듈 tf send와 같다(issue #143)."""
            out = []
            for x in (y for v in xs for y in v.split(",") if y):
                if x.startswith("sha256:"):
                    out.append(x)
                elif os.path.isfile(x):
                    with open(x, "rb") as f:
                        out.append(e.attach_put("@outer", f.read(), os.path.basename(x)))
                else:
                    raise TFError(f"첨부 {x!r}: 파일이 없고 sha256:<해시>도 아니에요")
            return out

        if a.cmd == "module":
            if a.mcmd == "show":
                r = dashboard.module_info(e, a.module.lstrip("/"))
            elif a.mcmd == "set-all":
                r = dashboard.set_all(e, a.backend, a.model, a.effort, a.user, a.via, a.dry_run)
                if not a.dry_run:
                    via("set-all", r)
            else:
                r = dashboard.set_model(e, a.module.lstrip("/"), a.model, a.user, a.via, a.backend, a.effort)
                via("set-model", r)
        elif a.hcmd == "send":
            text = sys.stdin.read() if a.text == "-" else a.text
            r = dashboard.act(e, "send", {"text": text, "title": a.title, "priority": a.priority,
                                          "refs": [x for x in a.refs.split(",") if x],
                                          "attachments": attach_refs(a.attach)})
            via("send", r)
        elif a.hcmd == "inbox":
            r = e.queue("@outer")
        elif a.hcmd == "board":
            r = dashboard.board(e)
        elif a.hcmd == "summary":
            r = dashboard.summary(e)
        elif a.hcmd == "list":
            r = dashboard.tickets(e, a.to, a.status, a.before, a.limit)
        elif a.hcmd == "cancel":
            r = dashboard.act(e, "cancel", {"id": a.id, "reason": a.reason})
            via("cancel", r)
        elif a.hcmd in ("pause", "resume"):
            r = getattr(e, a.hcmd + "_ticket")("@outer", a.id, a.reason)
            via(a.hcmd, r)
        elif a.hcmd == "edit":
            r = e.edit("@outer", a.id, **text_fields(a), priority=a.priority)
            via("edit", r)
        elif a.hcmd == "answer":
            if a.drop and a.attach:
                raise TFError("--drop에는 첨부를 붙일 수 없어요")
            r = e.drop("@outer", a.id, a.result) if a.drop else e.done("@outer", a.id, a.result, attach_refs(a.attach))
            via("answer", r)
        elif a.hcmd == "show":
            r = e.get("@outer", a.id)
        elif a.hcmd == "attachment":
            r = e.attach_info("@outer", a.ref)
        elif a.hcmd == "note":
            r = e.note("@outer", a.id, a.text, attach_refs(a.attach))
            via("note", r)
        elif a.hcmd == "apply":
            from .humanboard import apply
            text = sys.stdin.read() if a.file == "-" else open(a.file, encoding="utf-8").read()
            atts = {}  # --attach <티켓>:<파일|sha256:…> — 그 티켓 답에 붙는다(issue #450)
            for v in a.attach:
                tid, sep, ref = v.partition(":")
                if not sep or not tid or not ref:
                    raise TFError(f"apply --attach {v!r}: <티켓>:<파일 또는 sha256:해시>로 주세요")
                atts.setdefault(tid, []).extend(attach_refs([ref]))
            r = [{"id": tid, "choice": choice, "result": how} for tid, choice, how in apply(e, text, atts)]
            for x in r:
                if x["choice"] != "건너뜀":
                    via("answer", x)
        if getattr(a, "hcmd", None) in ("answer", "apply") and e.instance_paused():  # send는 dashboard.act가 notice를 싣는다(issue #448)
            print(e.INSTANCE_PAUSED_NOTICE, file=sys.stderr)
    except (TFError, APIError, OSError) as ex:  # APIError: --data JSON 오류(text_fields)
        print(json.dumps({"error": str(ex)}, ensure_ascii=False), file=sys.stderr)
        return 1
    _print(r)
    return 0


def hub_main(a):
    """taskforce hub — 대시보드 허브(issue #49). 설정은 ~/.config/taskforce/hub.toml(--config·TASKFORCE_HUB_CONFIG)."""
    from . import hub
    try:
        if a.hubcmd == "serve":
            h = hub.Hub(a.config, a.host, a.port)
            print(f"허브: {h.url} (끄려면 Ctrl-C) — 설정 {h.config}", flush=True)
            try:
                h.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                h.server_close()
        elif a.hubcmd == "add":
            _print(hub.add(a.name, a.url, a.config))
        elif a.hubcmd == "remove":
            hub.remove(a.name, a.config)
            print(f"뺐어요: {a.name}")
        elif a.hubcmd == "list":
            _print(hub.describe(a.config))
        elif a.hubcmd == "passwd":
            if a.stdin:
                pw = sys.stdin.readline().rstrip("\n")
            else:
                import getpass
                pw = getpass.getpass("새 비밀번호: ")
                if pw != getpass.getpass("한 번 더: "):
                    raise hub.HubError("두 번 적은 비밀번호가 달라요")
            hub.set_password(pw, a.config)
            print(f"비밀번호를 정했어요(해시만 저장) — {hub.config_path(a.config)}")
        elif a.hubcmd == "cf-email":
            _print(hub.cf_email(a.op, a.email, a.config))
    except hub.HubError as ex:
        print(f"거절: {ex}", file=sys.stderr)
        return 2
    return 0


MULTI = "여러 개는 반복(--refs A --refs B)하거나 쉼표(A,B)로"
ATTACH = "파일 경로(실행 디렉터리 기준, 올려서 붙인다) 또는 tf attach가 준 sha256:<해시>. " + MULTI
FILE = "글을 이 파일에서 읽는다('-'이면 표준 입력)"
CLOSE_ON_DONE = ("이 블로커가 done이고 남은 블로커가 없으면 기다리던 티켓을 그 결과로 닫는다 — 다시 깨우지 않는다(issue #280). "
                 "dropped·cancelled면 지금처럼 깨운다")
# --approval 승인 티켓 조건(core._check_approval) — 명령마다 누가 답해야 하는지만 다르다(issue #133)
APPROVAL = ("승인 티켓 ID. 조건: kind=decision · status=done · data.module=대상 모듈(여럿이면 쉼표 목록 또는 배열)"
            " · 답한 쪽 — ")
HUMAN = "사람 승인(@up으로 올라가 사람이 done 한 decision. Leader가 done 한 decision은 안 됨)"
LEADER = "Leader 승인(Leader가 done 한 decision, 또는 사람 승인)"
BY_DIFF = f"받는 종류 추가·스키마의 형식 변경·summary·version만이면 {LEADER}, 받는 종류 빼기·secrets면 {HUMAN}"


def text_args(p):
    """티켓 글(issue #105): --title 한 줄 · --body 마크다운(또는 --body-file) · --data 기계용 JSON."""
    p.add_argument("--title", help="한 줄 요약(무엇을, 왜) — 80자까지")
    p.add_argument("--body", help="마크다운 본문")
    p.add_argument("--body-file", help=FILE)
    p.add_argument("--data", help="기계가 읽는 JSON(받는 쪽 스키마로 검사)")


def read_text(inline, path):
    if inline is not None and path:
        raise APIError("글과 파일을 함께 줄 수 없어요(하나만)")
    if not path:
        return inline
    if path == "-":
        return sys.stdin.read()
    with open(path, encoding="utf-8") as f:
        return f.read()


def text_fields(a, legacy=None):
    """title·body·data 인자 — 안 준 것은 None(엔진이 그대로 둔다)."""
    if legacy is not None and a.data is not None:
        raise APIError("data JSON은 자리 인자와 --data 중 하나로만 주세요")
    raw = a.data if a.data is not None else legacy
    try:
        data = json.loads(raw) if raw is not None else None
    except ValueError as ex:
        raise APIError(f"data가 JSON이 아니에요: {ex}")
    return {"title": a.title, "body": read_text(a.body, a.body_file), "data": data}


def tf_main(argv=None):
    ap = argparse.ArgumentParser(prog="tf", description="taskforce 티켓 API(모듈용)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for n in ("next", "claim", "inbox", "backlog", "dir", "alive"):
        sub.add_parser(n)
    sub.add_parser("rules").add_argument("module", nargs="?")  # 다른 모듈 기준은 Leader·AU만
    sub.add_parser("guide")  # 매 턴 프롬프트에서 줄인 모듈 안내 전문(issue #196)
    sub.add_parser("timers").add_argument("module", nargs="?")  # issue #146
    sub.add_parser("wait").add_argument("--timeout", type=float, default=20)
    for n in ("take", "show"):
        sub.add_parser(n).add_argument("id")
    p = sub.add_parser("done"); p.add_argument("id"); p.add_argument("result", nargs="?", default="")
    p.add_argument("--result-file", help=FILE)
    p.add_argument("--attach", action="append", default=[], help=ATTACH)
    p = sub.add_parser("drop"); p.add_argument("id"); p.add_argument("reason", nargs="?", default="")
    p = sub.add_parser("cancel"); p.add_argument("id"); p.add_argument("reason", nargs="?", default="")
    p = sub.add_parser("progress"); p.add_argument("id"); p.add_argument("text")
    p = sub.add_parser("note"); p.add_argument("id"); p.add_argument("text", nargs="?")
    p.add_argument("--text-file", help=FILE)  # 따옴표 안 줄바꿈은 무인 실행 허용 판정에 막힌다(issue #424)
    p.add_argument("--attach", action="append", default=[], help=ATTACH)  # issue #292
    sub.add_parser("logs").add_argument("run")
    p = sub.add_parser("send"); p.add_argument("to"); p.add_argument("kind")
    p.add_argument("legacy_data", nargs="?", metavar="data-json", help="옛 형식 — --data와 같다")
    text_args(p)
    p.add_argument("--blocks"); p.add_argument("--priority"); p.add_argument("--refs", action="append", default=[], help=MULTI)
    p.add_argument("--deadline", type=float); p.add_argument("--attach", action="append", default=[], help=ATTACH)
    p.add_argument("--allow-duplicate", action="store_true",
                   help="같은 trace·받는 쪽·kind·근거·제목의 열린 티켓이 있어도 새로 만든다(issue #180)")
    p.add_argument("--fyi", action="store_true",
                   help="응답이 필요 없는 알림 — 받는 모듈을 깨우지 않고 다음 실행에 함께 넘긴다(issue #258). --blocks와 함께 못 씀")
    p.add_argument("--close-on-done", action="store_true", help=CLOSE_ON_DONE)
    p.add_argument("--after", action="append", default=[],
                   help="이 티켓이 done이 된 뒤에 시작한다(여러 번 주면 모두). 하나라도 dropped·cancelled면 새 티켓은 "
                        "취소된다 — 기다리려면 --blocks로 자기 티켓도 걸어 두세요(issue #281)")
    for n in ("block", "unblock"):
        q = sub.add_parser(n); q.add_argument("id"); q.add_argument("blocker")
    sub.choices["block"].add_argument("--close-on-done", action="store_true", help=CLOSE_ON_DONE)
    p = sub.add_parser("await", help="긴 비LLM 명령을 엔진에 맡기고 이 티켓은 쉰다 — 끝나면 결과와 함께 깨움(issue #330). "
                                     "명령 안에서는 tf를 못 쓴다 — 티켓 대기는 tf block <id> <blocker>(issue #374)")
    p.add_argument("id"); p.add_argument("--group", help="같은 자원을 쓰는 명령끼리 줄 세움 — 동시 수는 층 config [await.groups](없으면 1)")
    p.add_argument("--timeout", help="제한 시간(예: 20m, 기본 30m) — 넘으면 끊고 실패로 깨움")
    p.add_argument("--then", help="깨어나면 할 일 — 결과 맨 위에 둔다(세션을 못 이어 붙여도 바로 이어 하게)")
    p.add_argument("command", nargs="+", help="-- 뒤에 명령과 인자")
    tk = sub.add_parser("ticket").add_subparsers(dest="tcmd", required=True)  # issue #384
    for n in ("pause", "resume"):
        q = tk.add_parser(n); q.add_argument("id"); q.add_argument("--reason", default="")
    p = tk.add_parser("edit"); p.add_argument("id"); text_args(p); p.add_argument("--priority")
    p.add_argument("--refs", action="append", help=MULTI + " — 주면 refs 전체를 이 목록으로 바꾼다(--refs ''이면 비움)")
    p.add_argument("--attach", action="append", help=ATTACH + " — 주면 첨부 전체를 이 목록으로 바꾼다(--attach ''이면 비움)")
    p = sub.add_parser("supersede"); p.add_argument("id"); p.add_argument("--kind"); text_args(p); p.add_argument("--to")
    p = sub.add_parser("observe"); p.add_argument("--since"); p.add_argument("--limit", type=int, default=200); p.add_argument("--type")
    p.add_argument("--stats", action="store_true", help="흐름 지표(받는 쪽·종류별 대기·처리 시간·run_min·거절·토큰·비용, 모듈별 프롬프트 크기) — issue #179·#195·#205")
    p.add_argument("--usage", action="store_true", help="티켓별 토큰·비용·턴·도구별 사용량, 비용 큰 순서로 --limit개 — issue #255")
    p.add_argument("--until", help="--stats·--usage 기간 끝(ISO시각, 그 시각 앞까지)")
    p = sub.add_parser("subscribe"); p.add_argument("--since-seq", type=int); p.add_argument("--on", nargs="+")
    p.add_argument("--timeout", type=float, default=20)
    p = sub.add_parser("update-contract"); p.add_argument("module")
    p.add_argument("--approval", required=True, help=APPROVAL + BY_DIFF)
    p = sub.add_parser("charter"); p.add_argument("module", nargs="?")
    p.add_argument("--pack")  # 팩의 CHARTER.md(install·upgrade가 등록할 것)와 pack_hash도 본다(issue #62)
    p = sub.add_parser("update-charter"); p.add_argument("module")
    p.add_argument("--approval", required=True, help=APPROVAL + LEADER + "(Leader 자신의 R&R은 " + HUMAN + ")."
                   " data.charter = 승인한 CHARTER.md 전문 또는 tf charter의 home_hash 앞 12자도 있어야 함")
    p = sub.add_parser("install"); p.add_argument("pack")
    p.add_argument("--approval", required=True, help=APPROVAL + "새 설치는 " + HUMAN + ". --upgrade면 코드만 바뀔 때 "
                   + LEADER + ", 계약이 바뀌면 " + BY_DIFF + ". 팩 CHARTER.md가 등록본과 다르면 data.charter(tf charter --pack의"
                   " pack_hash 앞 12자)도 있어야 함")
    p.add_argument("--upgrade", action="store_true")  # 이미 설치된 모듈의 코드를 팩으로 갱신(issue #26)
    p = sub.add_parser("uninstall"); p.add_argument("module")  # issue #124
    p.add_argument("--approval", required=True, help=APPROVAL + HUMAN)
    for n in ("pause", "resume"):
        p = sub.add_parser(n); p.add_argument("module"); p.add_argument("--reason", default="")
    p = sub.add_parser("restart"); p.add_argument("reason", nargs="?", default="")
    p = sub.add_parser("engine-upgrade"); p.add_argument("--check", action="store_true")  # issue #120
    p.add_argument("--reason", default="")
    p = sub.add_parser("attach"); p.add_argument("file")
    p = sub.add_parser("fetch"); p.add_argument("ref"); p.add_argument("out")
    sub.add_parser("share").add_argument("file")  # 첨부하고 공유 링크까지(issue #102)
    a = ap.parse_args(argv)
    lst = lambda vs: [x for v in vs for x in v.split(",") if x] or None  # noqa: E731

    def attach_refs(s):
        """--attach 값: sha256:<해시>는 그대로, 파일 경로는 올려서 그 참조로(issue #93)."""
        out = []
        for x in lst(s) or []:
            if x.startswith("sha256:"):
                out.append(x)
            elif os.path.isfile(x):
                with open(x, "rb") as f:
                    out.append(c.call("attach_put", data=base64.b64encode(f.read()).decode(), name=os.path.basename(x)))
            else:
                raise APIError(f"첨부 {x!r}: 파일이 없고 sha256:<해시>도 아니에요")
        return out or None

    if a.cmd == "guide":  # 엔진에 묻지 않는다
        from .sdk.agent_module import TF_GUIDE_MORE
        print(TF_GUIDE_MORE)
        return 0
    try:
        c = Client()
        if a.cmd in ("next", "claim", "inbox", "backlog", "alive"):
            r = c.call(a.cmd)
        elif a.cmd == "wait":
            r = c.call("wait", timeout=a.timeout)
        elif a.cmd == "dir":
            r = c.call("directory")
        elif a.cmd == "timers":
            r = c.call("timers", module=a.module)
        elif a.cmd == "rules":
            print((c.call("rules", module=a.module) if a.module else c.call("rules"))["text"] or "(규칙 없음)")
            return 0
        elif a.cmd == "take":
            r = c.call("take", id=a.id)
        elif a.cmd == "show":
            r = c.call("get", id=a.id)
        elif a.cmd == "done":
            r = c.call("done", id=a.id, result=read_text(a.result or None, a.result_file) or "",
                       attachments=attach_refs(a.attach))
        elif a.cmd == "drop":
            r = c.call("drop", id=a.id, reason=a.reason)
        elif a.cmd == "progress":
            r = c.call("progress", id=a.id, text=a.text)
        elif a.cmd == "note":
            r = c.call("note", id=a.id, text=read_text(a.text, a.text_file) or "", attachments=attach_refs(a.attach))
        elif a.cmd == "logs":
            r = c.call("logs", run=a.run)
        elif a.cmd == "cancel":
            r = c.call("cancel", id=a.id, reason=a.reason)
        elif a.cmd == "send":
            f = text_fields(a, a.legacy_data)
            if f["title"] is None and f["body"] is None:
                print("알림: --title·--body 없이 보냈어요 — 엔진이 data에서 제목·본문을 채워요. "
                      "사람이 읽을 글은 --title·--body(--body-file)로 쓰세요", file=sys.stderr)
            kw = dict(to=a.to, kind=a.kind, **f, blocks=a.blocks, priority=a.priority,
                      refs=lst(a.refs), deadline=a.deadline, attachments=attach_refs(a.attach),
                      **({"fyi": True} if a.fyi else {}),  # 줄 때만 — 옛 데몬이 모르는 인자로 거절하지 않게
                      **({"close_on_done": True} if a.close_on_done else {}),
                      **({"after": a.after} if a.after else {}))
            try:  # 같은 근거로 이미 보낸 열린 티켓이 있으면 엔진이 새로 만들지 않는다(issue #180)
                r = c.call("send", **kw, dedupe=not a.allow_duplicate)
            except APIError as e:
                if "dedupe" not in str(e):
                    raise
                r = c.call("send", **kw)  # 옛 데몬은 dedupe를 몰라 거절한다(만들기 전) — 예전처럼 보낸다
            existing = isinstance(r, dict) and r.get("existing")
            if isinstance(r, dict) and "existing" in r:
                r = r["id"]  # stdout은 예전처럼 티켓 ID 하나(스크립트·bridge가 읽는다)
            if existing:
                print(f"새로 만들지 않았어요: 같은 trace·받는 쪽·kind·근거(approval·refs)·제목의 열린 티켓 {r}가 이미 있어요"
                      + (f" — {a.blocks}의 블로커로 걸었어요" if a.blocks else "")
                      + ". 꼭 새로 만들려면 --allow-duplicate", file=sys.stderr)
            try:  # 같은 일을 이미 보냈을 수 있다 — 막지 않고 알린다(issue #174). 옛 데몬은 similar를 몰라 건너뛴다
                similar = c.call("similar", id=r) if isinstance(r, str) and not existing else []
            except APIError:
                similar = []
            for s in similar:
                print(f"경고: 같은 trace·받는 쪽·kind 티켓이 이미 있어요 — {s['id']}({s['status']}, {s['from']})"
                      + (" · 같은 근거(approval·refs)" if s["same_basis"] else ""), file=sys.stderr)
        elif a.cmd in ("block", "unblock"):
            r = c.call(a.cmd, id=a.id, blocker=a.blocker,
                       **({"close_on_done": True} if getattr(a, "close_on_done", False) else {}))
            if isinstance(r, dict) and r.get("warning"):  # 사람 결정 뒤의 블로커(issue #176)
                print(r["warning"], file=sys.stderr)
        elif a.cmd == "await":
            cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
            r = c.call("await", id=a.id, command=cmd, group=a.group, timeout=a.timeout, then=a.then, cwd=os.getcwd())
            print(f"{a.id}를 {r}의 블로커로 쉬게 했어요 — 이제 실행을 끝내세요. 명령이 끝나면 결과와 함께 다시 깨워요",
                  file=sys.stderr)
        elif a.cmd == "ticket" and a.tcmd == "edit":
            r = c.call("edit", id=a.id, **text_fields(a), priority=a.priority,
                       refs=None if a.refs is None else lst(a.refs) or [],
                       attachments=None if a.attach is None else attach_refs(a.attach) or [])
        elif a.cmd == "ticket":
            r = c.call(a.tcmd + "_ticket", id=a.id, reason=a.reason)
        elif a.cmd == "supersede":
            r = c.call("supersede", id=a.id, kind=a.kind, **text_fields(a), to=a.to)
        elif a.cmd == "observe" and a.stats:
            r = c.call("flow", since=a.since, until=a.until)
        elif a.cmd == "observe" and a.usage:
            r = c.call("usage", since=a.since, until=a.until, limit=a.limit)
        elif a.cmd == "observe":
            r = c.call("observe", since=a.since, limit=a.limit, type=a.type)
        elif a.cmd == "subscribe":
            r = c.call("subscribe", since_seq=a.since_seq, on=a.on, timeout=a.timeout)
        elif a.cmd == "update-contract":
            r = c.call("update_contract", module=a.module, approval=a.approval)
        elif a.cmd == "charter":
            if a.pack:
                r = c.call("charter", module=a.module, pack=os.path.abspath(a.pack) if os.path.exists(a.pack) else a.pack)
            else:
                r = c.call("charter", module=a.module)
        elif a.cmd == "update-charter":
            r = c.call("update_charter", module=a.module, approval=a.approval)
        elif a.cmd == "install":
            r = c.call("upgrade" if a.upgrade else "install", pack=os.path.abspath(a.pack) if os.path.exists(a.pack) else a.pack, approval=a.approval)
        elif a.cmd == "uninstall":
            r = c.call("uninstall", module=a.module, approval=a.approval)
        elif a.cmd in ("pause", "resume"):
            r = c.call(a.cmd, module=a.module, reason=a.reason)
        elif a.cmd == "restart":
            r = c.call("restart", reason=a.reason)
        elif a.cmd == "engine-upgrade":
            if a.check:
                r = c.call("engine_upgrade", check=True)
                _print(r)
                return UPGRADE_PENDING if r["pending"] else 0
            r = c.call("engine_upgrade", _timeout=900, reason=a.reason)  # 다시 설치는 몇 분 걸릴 수 있다
        elif a.cmd == "attach":
            with open(a.file, "rb") as f:
                r = c.call("attach_put", data=base64.b64encode(f.read()).decode(), name=a.file)
        elif a.cmd == "share":
            with open(a.file, "rb") as f:
                ref = c.call("attach_put", data=base64.b64encode(f.read()).decode(), name=os.path.basename(a.file))
            r = c.call("share", ref=ref, name=os.path.basename(a.file))
        elif a.cmd == "fetch":
            with open(a.out, "wb") as f:
                f.write(base64.b64decode(c.call("attach_get", ref=a.ref)))
            r = a.out
        if a.cmd in SHORT_REPLY and isinstance(r, dict) and "id" in r:
            r = {"id": r["id"], "status": r.get("status")}  # 끝낸 쪽은 내용을 안다 — 전체는 tf show(issue #435)
        _print(r)
    except (APIError, OSError) as ex:
        print(f"거절: {ex}", file=sys.stderr)
        if os.environ.get("TF_AWAIT") and not os.environ.get("TF_API"):
            # tf await 명령 안의 tf — 토큰이 없어 다시 불러도 계속 실패한다. 폴링 루프가 제한 시간을 다 쓰지 않게
            # await 명령의 프로세스 그룹을 통째로 끝내 바로 실패로 깨운다(issue #374)
            why = ("tf await 명령 안에서는 tf를 못 써요 — 이 await를 실패로 끝내요(exit -15). "
                   "티켓을 기다리려면 tf block <id> <blocker>")
            print(why, file=sys.stderr, flush=True)
            if os.environ.get("TF_AWAIT_LOG"):  # 스크립트가 오류 출력을 삼켜도 결과 log_tail에 남게(issue #510)
                try:
                    with open(os.environ["TF_AWAIT_LOG"], "a", encoding="utf-8") as f:
                        f.write(f"\n[tf] {why} (부른 명령: tf {a.cmd})\n")
                except OSError:
                    pass
            os.killpg(os.getpgrp(), signal.SIGTERM)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(engine_main())
