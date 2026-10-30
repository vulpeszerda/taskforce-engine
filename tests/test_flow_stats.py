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
        with self.assertRaisesRegex(TFError, "Leader·AU만"):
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
