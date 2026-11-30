"""흐름 지표 tf observe --stats(issue #179) — 관찰 기록을 받는 쪽·종류별 대기·처리 시간·run_min·거절로 집계한다."""
import datetime
import json
import os
import unittest

from taskforce.core import TFError
from taskforce.runner import Runner
from taskforce.sdk.claude import AgentResult, _consume

from helpers import module, project


class FlowStats(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        for mid, acc in (("Leader", ["directive", "report", "incident"]), ("AU", ["audit-request"]),
                         ("ST", ["recall"])):
            self.e.register(module(self.dir, mid, acc)[1])
        self.now = 1_800_000_000.0
        self.e.clock = lambda: self.now

    def at(self, minutes):
        self.now = 1_800_000_000.0 + minutes * 60

    def test_wait_lead_run_rewakes_outcomes(self):
        self.at(0)
        a = self.e.send("/Leader", "/ST", "recall", {})
        b = self.e.send("/Leader", "/ST", "recall", {})
        self.at(2)
        self.e.take("/ST", a)                       # a 대기 2분
        self.at(5)
        x = self.e.send("/ST", "/Leader", "report", {}, blocks=a)  # a 내려놓음(doing 3분)
        self.e.take("/Leader", x)
        self.at(6)
        self.e.done("/Leader", x, "ok")
        self.e.take("/ST", a)                       # 다시 깨어남
        self.at(10)
        self.e.done("/ST", a, "ok")                 # doing 4분, 처리 10분
        self.e.take("/ST", b)                       # b 대기 10분
        self.at(11)
        self.e.drop("/ST", b, "못 함")              # doing 1분, 처리 11분
        with self.assertRaises(TFError):
            self.e.send("/Leader", "/ST", "build", {})

        r = self.e.flow_stats("/AU")
        st = next(g for g in r["groups"] if g["to"] == "/ST" and g["kind"] == "recall")
        self.assertEqual(st["received"], 2)
        self.assertEqual(st["wait_min"], {"p50": 2.0, "p90": 10.0, "n": 2})
        self.assertEqual(st["lead_min"], {"p50": 10.0, "p90": 11.0, "n": 2})
        self.assertEqual(st["run_min"], 8.0)
        self.assertEqual(st["rewakes"], 1)
        self.assertEqual(st["outcomes"], {"done": 1, "dropped": 1})
        self.assertEqual(st["open"], 0)
        self.assertEqual(r["groups"][0]["to"], "/ST")  # run_min 큰 순
        rej = next(g for g in r["groups"] if g["kind"] == "build")
        self.assertEqual(rej["received"], 0)
        self.assertEqual(sum(rej["rejected"].values()), 1)
        self.assertEqual({k: r["total"][k] for k in ("received", "run_min", "rejected")},
                         {"received": 3, "run_min": 9.0, "rejected": 1})

    def run_end(self, mid, code, summary, ticket=None):
        rid = f"R-{len(self.e.store.db.execute('SELECT id FROM runs').fetchall()) + 1:06d}"
        with self.e.store.tx() as db:
            db.execute("INSERT INTO runs(id,module,mode,token_hash,started_at,status) VALUES(?,?,?,?,?,?)",
                       (rid, mid, "oneshot", rid, self.now, "running"))
        if ticket:
            self.e.take("/" + mid, ticket, run_id=rid)
        self.runner._end(rid, mid, code, summary)

    def test_usage(self):
        """run.ended의 usage를 처리한 티켓의 받는 쪽·종류로 합하고, 실패한 실행 몫은 따로(issue #195)."""
        self.runner = Runner(self.e, "unix:/nowhere")
        os.makedirs(os.path.join(self.e.dir, "runs"), exist_ok=True)
        self.at(0)
        old = self.e.send("/Leader", "/ST", "recall", {})
        self.at(10)
        a = self.e.send("/Leader", "/ST", "recall", {})
        since = self.e.observe("/Leader")[-1]["at"]
        u = {"agent": "claude", "input_tokens": 10, "output_tokens": 20, "cache_read_input_tokens": 1000,
             "cache_creation_input_tokens": 300, "cost_usd": 1.25, "turns": 4}
        self.run_end("ST", 0, {"handled": [a], "usage": u, "prompt_chars": 100}, ticket=a)
        self.run_end("ST", 1, {"handled": [a], "usage": dict(u, cost_usd=0.5), "failure": "quota"})
        self.run_end("ST", 0, {"handled": [old], "usage": u, "prompt_chars": 150})  # 기간 전에 만든 티켓도 그 종류로
        self.run_end("AU", 0, {"usage": dict(u, turns=True)})        # 티켓 없음 → (모듈, None), bool은 세지 않음
        self.run_end("AU", 1, None)                                   # 요약 없이 죽은 실행

        r = self.e.flow_stats("/AU", since=since)
        st = next(g for g in r["groups"] if g["to"] == "/ST")
        self.assertEqual(st["usage"], {"runs": 3, "input_tokens": 30, "output_tokens": 60,
                                       "cache_read_input_tokens": 3000, "cache_creation_input_tokens": 900,
                                       "cost_usd": 3.0, "turns": 12, "failed": {"runs": 1, "cost_usd": 0.5}})
        au = next(g for g in r["groups"] if g["to"] == "/AU" and g["kind"] is None)
        self.assertEqual((au["usage"]["runs"], au["usage"]["turns"], au["usage"]["failed"]), (2, 0, {"runs": 1, "cost_usd": 0}))
        self.assertEqual(r["total"]["usage"]["runs"], 5)
        self.assertEqual(r["total"]["usage"]["cost_usd"], 4.25)
        self.assertEqual(r["total"]["usage"]["failed"], {"runs": 2, "cost_usd": 0.5})
        # 모듈별 시스템 프롬프트 크기의 기간 첫 값·마지막 값 — 값이 없는 실행은 건너뛴다(issue #205)
        self.assertEqual(r["prompt_chars"], {"/ST": {"first": 100, "last": 150}})

    def test_text_sizes(self):
        """지금의 층 규칙·모듈 홈 글 크기와 tf 코드 줄 수 — 다른 홈을 못 읽는 AU·Leader가 기준선과 견준다(issue #342)."""
        with open(os.path.join(self.e.dir, "rules.md"), "w", encoding="utf-8") as f:
            f.write("규칙 다섯\n")
        st = self.e.store.module("ST")["root"]
        os.makedirs(os.path.join(st, "skills", "a"))
        for rel, text in (("RULES.md", "abc"), ("MODULE.md", "12345"), ("skills/a/SKILL.md", "xy")):
            with open(os.path.join(st, rel), "w", encoding="utf-8") as f:
                f.write(text)
        s = self.e.flow_stats("/Leader")["sizes"]
        self.assertEqual(s["rules"], {"inherited": 0, "local": 5})
        self.assertEqual(s["modules"]["/ST"], {"CHARTER.md": 0, "RULES.md": 3, "GOALS.md": 0, "MODULE.md": 5,
                                               "prompt": 8, "skills": 2})
        self.assertNotIn("/AU", s["modules"])  # 홈 글이 없는 모듈은 뺀다
        self.assertGreater(s["code_lines"], 1000)

    def test_claude_usage_fields(self):
        """claude CLI 결과에서 cache_creation과 모델별 몫(modelUsage)을 옮긴다(issue #195)."""
        res = AgentResult()
        _consume(json.dumps({"type": "result", "result": "ok", "total_cost_usd": 2.0, "num_turns": 3,
                             "usage": {"input_tokens": 1, "output_tokens": 2, "cache_read_input_tokens": 3,
                                       "cache_creation_input_tokens": 4},
                             "modelUsage": {"claude-opus-5-5": {"inputTokens": 1, "outputTokens": 2, "cacheReadInputTokens": 3,
                                                                "cacheCreationInputTokens": 4, "costUSD": 1.5},
                                            "claude-haiku-4-5": {"inputTokens": 5, "costUSD": 0.5}}}), res)
        self.assertEqual(res.usage["cache_creation_input_tokens"], 4)
        self.assertEqual(res.usage["models"]["claude-opus-5-5"]["cost_usd"], 1.5)
        self.assertEqual(res.usage["models"]["claude-haiku-4-5"]["input_tokens"], 5)
        res = AgentResult()
        _consume(json.dumps({"type": "result", "result": "ok", "usage": {}}), res)
        self.assertNotIn("models", res.usage)

    def test_claude_usage_split_results(self):
        """응답이 여러 번 나뉘어 result가 두 번 와도 겉 칸은 실행 전체 합이다 — cost·modelUsage는 누적값(issue #480)."""
        res = AgentResult()
        _consume(json.dumps({"type": "result", "result": "a", "total_cost_usd": 1.0, "num_turns": 40,
                             "usage": {"input_tokens": 10, "output_tokens": 20, "cache_read_input_tokens": 2000,
                                       "cache_creation_input_tokens": 30},
                             "modelUsage": {"m": {"cacheReadInputTokens": 2000, "costUSD": 1.0}}}), res)
        _consume(json.dumps({"type": "result", "result": "b", "total_cost_usd": 1.2, "num_turns": 1,
                             "usage": {"input_tokens": 1, "output_tokens": 2, "cache_read_input_tokens": 100,
                                       "cache_creation_input_tokens": 3},
                             "modelUsage": {"m": {"cacheReadInputTokens": 2100, "costUSD": 1.2}}}), res)
        self.assertEqual(res.text, "b")
        self.assertEqual((res.usage["turns"], res.usage["input_tokens"], res.usage["output_tokens"],
                          res.usage["cache_read_input_tokens"], res.usage["cache_creation_input_tokens"]),
                         (41, 11, 22, 2100, 33))
        self.assertEqual(res.usage["cache_read_input_tokens"], res.usage["models"]["m"]["cache_read_input_tokens"])
        self.assertEqual(res.usage["cost_usd"], 1.2)

    def test_claude_permission_denials(self):
        """허용 목록에 안 맞아 막힌 호출은 명령 원문을 usage.permission_denials에 남긴다(issue #390)."""
        res = AgentResult()
        _consume(json.dumps({"type": "result", "result": "ok", "usage": {}, "permission_denials": [
            {"tool_name": "Bash", "tool_use_id": "a", "tool_input": {"command": "python3 bin/x.py deploy 2>&1 | tail -5"}},
            {"tool_name": "Read", "tool_use_id": "b", "tool_input": {"file_path": "/srv/other/a.md"}},
            "junk"]}), res)
        self.assertEqual(res.usage["permission_denials"], [
            {"tool": "Bash", "target": "python3 bin/x.py deploy 2>&1 | tail -5"},
            {"tool": "Read", "target": "/srv/other/a.md"}])
        res = AgentResult()
        _consume(json.dumps({"type": "result", "result": "ok", "usage": {}, "permission_denials": []}), res)
        self.assertNotIn("permission_denials", res.usage)

    def test_permission_denied_note(self):
        """막힌 호출이 있으면 처리한 첫 티켓에 "사람이 해야 함" error note와 run.permission_denied를 남기고,
        티켓 상태는 그대로 둔다(issue #413)."""
        self.runner = Runner(self.e, "unix:/nowhere")
        os.makedirs(os.path.join(self.e.dir, "runs"), exist_ok=True)
        a = self.e.send("/Leader", "/ST", "recall", {})
        d = [{"tool": "Bash", "target": "rm -rf .git"}, {"tool": "Write", "target": "/x/.claude/a.md"}]
        self.e.take("/ST", a)
        self.e.done("/ST", a, "다른 길로 끝냄")
        self.run_end("ST", 0, {"handled": [a], "usage": {"permission_denials": d}})
        self.run_end("ST", 0, {"handled": [a], "usage": {}})  # 막힌 것 없음 → 남기지 않음
        ev = [x for x in self.e.observe("/Leader", type_prefix="run.permission_denied")]
        self.assertEqual(len(ev), 1)
        self.assertEqual((ev[0]["ticket"], ev[0]["denials"]), (a, d))
        notes = [x["text"] for x in self.e.store.db.execute(
            "SELECT text FROM thread WHERE ticket_id=? AND type='error'", (a,))]
        self.assertEqual(len(notes), 1)
        self.assertIn("- 사람이 해야 함: Bash rm -rf .git\n- 사람이 해야 함: Write /x/.claude/a.md", notes[0])
        self.assertEqual(self.e.store.ticket(a)["status"], "done")

    def test_claude_tool_tally(self):
        """턴별 usage·tool_use·tool_result로 도구별 호출 수와 늘린 입력 토큰, 큰 결과를 센다(issue #255)."""
        res = AgentResult()

        def turn(mid, ctx, *uses, parent=None):
            _consume(json.dumps({"type": "assistant", "parent_tool_use_id": parent, "message": {
                "id": mid, "usage": {"input_tokens": 1, "cache_read_input_tokens": ctx - 1},
                "content": [{"type": "tool_use", "id": i, "name": n, "input": inp} for i, n, inp in uses]}}), res)

        def results(*items):
            _consume(json.dumps({"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": i, "content": c} for i, c in items]}}), res)

        turn("m1", 1000, ("a", "Read", {"file_path": "/x/big.py"}), ("b", "Bash", {"command": "git log --oneline"}))
        results(("a", "x" * 300), ("b", [{"type": "text", "text": "y" * 100}]))
        turn("m2", 1400, ("c", "Bash", {"command": "/usr/bin/git status"}))   # +400 → Read 300, Bash git 100
        turn("m2", 1400)                                                      # 같은 메시지의 다음 줄 — 다시 나누지 않는다
        turn("s1", 99999, ("z", "Read", {"file_path": "/sub"}), parent="c")   # 하위 에이전트 — 세지 않는다
        results(("c", "z" * 50))
        turn("m3", 1500)                                                      # +100 → Bash git
        _consume(json.dumps({"type": "result", "result": "ok", "usage": {}}), res)
        self.assertEqual(res.usage["tools"], {"Read": {"calls": 1, "added_tokens": 300},
                                              "Bash git": {"calls": 2, "added_tokens": 200}})
        self.assertEqual(res.usage["largest_results"][0], {"tool": "Read", "target": "/x/big.py", "chars": 300})
        self.assertEqual(len(res.usage["largest_results"]), 3)
        res = AgentResult()
        _consume(json.dumps({"type": "result", "result": "ok", "usage": {}}), res)
        self.assertNotIn("tools", res.usage)                                   # 도구를 안 썼으면 칸이 없다

    def test_usage_report(self):
        """tf observe --usage — 실행 usage를 처리한 티켓별로 합하고 비용 순, 도구별 합·큰 결과는 total에(issue #255)."""
        self.runner = Runner(self.e, "unix:/nowhere")
        os.makedirs(os.path.join(self.e.dir, "runs"), exist_ok=True)
        self.at(0)
        a = self.e.send("/Leader", "/ST", "recall", "본문", title="싼 일", data={})
        b = self.e.send("/Leader", "/AU", "audit-request", "본문", title="비싼 일", data={})
        since = self.e.observe("/Leader")[-1]["at"]
        u = {"input_tokens": 10, "output_tokens": 20, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 300,
             "cost_usd": 1.0, "turns": 4, "tools": {"Read": {"calls": 2, "added_tokens": 500}},
             "largest_results": [{"tool": "Read", "target": "/a", "chars": 900}]}
        self.run_end("ST", 0, {"handled": [a], "usage": u}, ticket=a)
        self.run_end("AU", 0, {"handled": [b], "usage": dict(u, cost_usd=2.0, tools={"Bash git": {"calls": 1, "added_tokens": 50}})},
                     ticket=b)
        self.run_end("AU", 1, {"handled": [b], "usage": dict(u, cost_usd=0.5, largest_results=[])})
        self.run_end("ST", 0, {"backend": "kimi", "usage": {"agent": "kimi", "cost_usd": 0.1}})  # 티켓 없음 → 모듈로
        self.at(120)
        self.run_end("ST", 0, {"handled": [a], "usage": u})                    # 기간 밖
        until = self.e.observe("/Leader")[-1]["at"]

        r = self.e.usage_report("/Leader", since=since, until=until)
        self.assertEqual([t["ticket"] for t in r["tickets"]], [b, a, None])
        top = r["tickets"][0]
        self.assertEqual((top["to"], top["kind"], top["title"], top["runs"], top["failed_runs"], top["turns"], top["cost_usd"]),
                         ("/AU", "audit-request", "비싼 일", 2, 1, 8, 2.5))
        self.assertEqual(top["tools"], {"Read": {"calls": 2, "added_tokens": 500}, "Bash git": {"calls": 1, "added_tokens": 50}})
        self.assertEqual(r["tickets"][2]["to"], "/ST")
        self.assertEqual((r["total"]["runs"], r["total"]["tickets"], r["total"]["cost_usd"]), (4, 3, 3.6))
        self.assertEqual(r["total"]["tools"]["Read"], {"calls": 4, "added_tokens": 1000})
        self.assertEqual(r["total"]["largest_results"][0], {"tool": "Read", "target": "/a", "chars": 900, "ticket": a})
        bk = r["total"]["backends"]  # CLI별 합(issue #320) — backend가 없는 옛 요약은 claude
        self.assertEqual({k: (v["runs"], v["cost_usd"]) for k, v in bk.items()}, {"claude": (3, 3.5), "kimi": (1, 0.1)})
        self.assertEqual(len(self.e.usage_report("/AU", since=since, until=until, limit=1)["tickets"]), 1)
        with self.assertRaisesRegex(TFError, "Leader·AU·AR만"):
            self.e.usage_report("/ST")

    def test_window_and_permission(self):
        self.at(0)
        self.e.send("/Leader", "/ST", "recall", {})
        since = self.e.observe("/Leader")[-1]["at"]
        self.at(120)
        self.e.send("/Leader", "/ST", "recall", {})
        later = self.e.observe("/Leader")[-1]["at"]
        self.assertEqual(self.e.flow_stats("/Leader", until=later)["total"]["received"], 1)
        self.assertEqual(self.e.flow_stats("/Leader", since=later)["total"]["received"], 1)
        self.assertEqual(self.e.flow_stats("/Leader", since=since)["total"]["received"], 2)
        open_ = self.e.flow_stats("/Leader")["groups"][0]
        self.assertEqual((open_["open"], open_["wait_min"]["p50"]), (2, None))
        with self.assertRaisesRegex(TFError, "Leader·AU·AR만"):
            self.e.flow_stats("/ST")

    def test_window_compares_time_not_text(self):
        """--since·--until은 시각으로 비교한다 — 시간대 표기가 달라도 같은 순간이면 같은 기간(issue #202)."""
        self.at(0)
        self.e.send("/Leader", "/ST", "recall", {})
        self.at(120)
        self.e.send("/Leader", "/ST", "recall", {})
        later = self.e.observe("/Leader")[-1]["at"]
        dt = datetime.datetime.strptime(later, "%Y-%m-%dT%H:%M:%S%z")
        utc = dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        far = dt.astimezone(datetime.timezone(datetime.timedelta(hours=-11))).isoformat()
        naive = dt.astimezone().replace(tzinfo=None).isoformat()  # 시간대 없음 = 로컬
        for at in (utc, far, naive):
            self.assertEqual(self.e.flow_stats("/Leader", until=at)["total"]["received"], 1, at)
            self.assertEqual(self.e.flow_stats("/Leader", since=at)["total"]["received"], 1, at)
            self.assertEqual(len(self.e.observe("/Leader", since=at, type_prefix="ticket.created")), 1, at)
        for bad in ("어제", "2026-13-01"):
            with self.assertRaisesRegex(TFError, "--since"):
                self.e.observe("/Leader", since=bad)
            with self.assertRaisesRegex(TFError, "--until"):
                self.e.flow_stats("/Leader", until=bad)


if __name__ == "__main__":
    unittest.main()
