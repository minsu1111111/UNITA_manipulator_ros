#!/usr/bin/env python3
"""가짜 정책 호스트 — 학습한 모델도 lerobot 도 GPU 도 없이 policy 노드를 시험한다.

policy 노드가 `-p mock_policy:=true` 일 때 시스템 python 으로 이 파일을 띄운다. 필요한 것: pyzmq.

처음 받은 관절 상태를 중심으로 몸통 관절을 ±amp 도, period 초 주기 사인파로 흔드는 동작 청크를 돌려준다.
(위상은 노드가 보내는 step = 실행한 동작 수 기준이라, 로봇이 기다린 시간이 있어도 청크가 매끄럽게 이어진다)
--latency 로 추론 시간을 흉내 낸다 (GPU 는 0.1~0.3 s, 이 노트북 CPU 의 SmolVLA 는 약 16 s).

    python3 mock_policy_host.py --cameras left_wrist,right_wrist --latency 0.2
"""

import argparse
import logging
import math
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from policy_core import serve  # noqa: E402

logger = logging.getLogger("policy_host")


class MockPolicy:
    def __init__(self, cameras: list[str], action_dim: int, chunk: int, latency: float, amp: float):
        self.cameras, self.action_dim, self.chunk = cameras, action_dim, chunk
        self.latency, self.amp = latency, amp
        self.period, self.fps = 4.0, 30.0
        self.base = None  # 처음 받은 자세 — 이걸 중심으로 흔든다

    def info(self) -> dict:
        return {
            "type": "mock",
            "device": "cpu",
            "image_names": self.cameras,
            "action_dim": self.action_dim,
            "chunk": self.chunk,
            "infer_s": self.latency,
        }

    def infer(
        self, state: list[float], images: dict[str, bytes], task: str, step: int = 0
    ) -> list[list[float]]:
        if len(state) != self.action_dim:
            raise ValueError(f"관절 {len(state)}개, 정책은 {self.action_dim}개")
        missing = [c for c in self.cameras if c not in images]
        if missing:
            raise ValueError(f"카메라 {missing} 가 없다")
        if self.base is None:
            self.base = list(state)
        t_obs = step / self.fps  # 로봇 시간: 청크 첫 동작 = 관측 순간
        time.sleep(self.latency)
        out = []
        for t in range(self.chunk):
            d = self.amp * math.sin(2 * math.pi * (t_obs + t / self.fps) / self.period)
            # 6개마다 마지막(그리퍼)은 그대로
            out.append([s if (i % 6) == 5 else b + d for i, (s, b) in enumerate(zip(state, self.base))])
        return out


def main():
    ap = argparse.ArgumentParser(description="가짜 정책 호스트")
    ap.add_argument("--cameras", default="left_wrist,right_wrist", help="쉼표로. 빈 값이면 카메라 없음")
    ap.add_argument("--action_dim", type=int, default=12)
    ap.add_argument("--chunk", type=int, default=50)
    ap.add_argument("--latency", type=float, default=0.2)
    ap.add_argument("--amp", type=float, default=5.0, help="흔드는 크기 (도)")
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5560)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="[mock_policy_host] %(message)s")
    cams = [c for c in args.cameras.split(",") if c]
    serve(
        MockPolicy(cams, args.action_dim, args.chunk, args.latency, args.amp), bind=args.bind, port=args.port
    )


if __name__ == "__main__":
    main()
