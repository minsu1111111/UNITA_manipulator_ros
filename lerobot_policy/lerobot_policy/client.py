"""정책 호스트(hosts/policy_core.py)와 주고받는 ZMQ REQ 클라이언트. 프로토콜은 policy_core.py 머리 주석과 같다."""

import json

import zmq


class PolicyClient:
    def __init__(self, addr: str):
        self.addr = addr
        self.ctx = zmq.Context()
        self.sock = None
        self._open()

    def _open(self):
        self.sock = self.ctx.socket(zmq.REQ)
        self.sock.setsockopt(zmq.LINGER, 0)
        self.sock.connect(self.addr)

    def request(self, header: dict, blobs: list[bytes] = (), timeout_s: float = 30.0) -> dict:
        """보내고 응답을 기다린다. 시간 초과면 TimeoutError, 호스트가 실패를 알리면 RuntimeError."""
        self.sock.send_multipart([json.dumps(header).encode(), *blobs])
        if not self.sock.poll(int(timeout_s * 1000)):
            # REQ 소켓은 응답을 못 받으면 다음 send 를 못 한다 → 새로 연다
            self.sock.close()
            self._open()
            raise TimeoutError(f"정책 호스트 응답 없음 ({timeout_s:.0f} s, {self.addr})")
        rep = json.loads(self.sock.recv())
        if not rep.get("ok"):
            raise RuntimeError(rep.get("error", "알 수 없는 오류"))
        return rep

    def info(self, timeout_s: float) -> dict:
        return self.request({"kind": "info"}, timeout_s=timeout_s)

    def infer(
        self, state: list[float], images: dict[str, bytes], task: str, timeout_s: float, step: int = 0
    ) -> dict:
        """step = 관측 순간까지 실행한 동작 수 (가짜 정책이 로봇 시간을 따라가는 데 쓴다. 실제 정책은 무시)."""
        names = list(images)
        return self.request(
            {"kind": "infer", "state": state, "images": names, "task": task, "step": step},
            [images[n] for n in names],
            timeout_s=timeout_s,
        )

    def close(self):
        self.sock.close()
        self.ctx.term()
