"""모듈 쪽 클라이언트 — TF_API · TF_TOKEN 환경변수를 읽어 티켓 API를 부른다(SDK의 최소판)."""
import http.client
import json
import os
import socket


class _UnixConn(http.client.HTTPConnection):
    def __init__(self, path, timeout=60):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._path)
        self.sock = s


class APIError(Exception):
    pass


class Client:
    def __init__(self, api=None, token=None):
        api = api or os.environ.get("TF_API", "")
        if not api.startswith("unix:"):
            raise APIError("TF_API가 없어요 — 엔진이 실행한 모듈 안에서 써야 해요")
        self.path = api[5:]
        self.token = token or os.environ.get("TF_TOKEN", "")

    def call(self, op, _timeout=60, **args):
        c = _UnixConn(self.path, _timeout)
        body = json.dumps({k: v for k, v in args.items() if v is not None}, ensure_ascii=False).encode()
        c.request("POST", f"/v1/{op}", body=body,
                  headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        r = c.getresponse()
        data = json.loads(r.read() or b"{}")
        c.close()
        if not data.get("ok"):
            raise APIError(data.get("error", f"HTTP {r.status}"))
        return data.get("result")
