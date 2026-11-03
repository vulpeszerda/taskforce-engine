"""하트비트 루프(issue #267) — 할 일이 없으면 beat 동안 쉰다(스스로 깨워 쉬지 않고 돌지 않는다)."""
import threading
import time
import unittest

from taskforce.server import Service

from helpers import project


class IdleLoop(unittest.TestCase):
    def test_idle_serve_sleeps_for_beat(self):
        _, e = project()
        laps, real = [], e.tick_time
        e.tick_time = lambda elapsed: (laps.append(1), real(elapsed))
        svc, stop = Service(e), []
        th = threading.Thread(target=svc.serve, kwargs={"beat": 0.5, "until": lambda: stop}, daemon=True)
        th.start()
        try:
            time.sleep(1.2)
        finally:
            stop.append(1)
            svc._wake.set()
            th.join(5)
        self.assertLessEqual(len(laps), 5)  # beat 0.5초 × 1.2초 ≈ 3바퀴(고치기 전엔 수천 바퀴)


if __name__ == "__main__":
    unittest.main()
