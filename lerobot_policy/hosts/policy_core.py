"""정책 호스트 공용 부분 — ZMQ 요청/응답 루프. lerobot 을 import 하지 않는다.

policy_host.py      (실제 정책, lerobot env python 3.12 — GPU 가 있으면 CUDA) ─┐
mock_policy_host.py (가짜 정책, 시스템 python — lerobot 불필요)              ─┴─▶ serve(model, ...)

model 은 이 두 가지만 있으면 된다:
    info() -> dict      {"type", "device", "image_names": [...], "action_dim", "chunk", "infer_s"}
    infer(state, images, task, step) -> list[list[float]]   (chunk x action_dim, lerobot 단위)

ZMQ 프로토콜 (REP, 호스트가 bind. ROS 쪽 lerobot_policy/client.py 와 맞춰야 함):
    요청 멀티파트  [header_json, *jpeg]
        {"kind": "info"}
        {"kind": "infer", "state": [lerobot 단위 …], "images": [이름 …], "task": str, "step": int}
                                                        jpeg 는 images 순서, step = 노드가 지금까지 실행한 동작 수
    응답 단일 프레임 json
        {"ok": true, ...info}  /  {"ok": true, "actions": [[…]…], "infer_s": float}
        {"ok": false, "error": str}   (추론 실패. 호스트는 죽지 않고 다음 요청을 받는다)
    값의 단위는 lerobot 그대로 (관절 도, gripper 0~100). rad 변환은 ROS 쪽이 한다.
    pickle 은 쓰지 않는다 — 다른 PC 의 GPU 호스트에 붙을 때도 안전하게 (json + JPEG 바이트만).

종료: Ctrl+C(SIGINT) 와 SIGTERM 모두 KeyboardInterrupt 로 받아 끝난다.
"""

import json
import logging
import signal
import time

import zmq

logger = logging.getLogger("policy_host")


def _sigterm_as_interrupt(signum, frame):
    raise KeyboardInterrupt


def serve(model, *, bind: str, port: int):
    """요청을 하나씩 받아 처리한다. Ctrl+C / SIGTERM 까지."""
    signal.signal(signal.SIGTERM, _sigterm_as_interrupt)
    ctx = zmq.Context()
    sock = ctx.socket(zmq.REP)
    sock.setsockopt(zmq.LINGER, 0)
    sock.bind(f"tcp://{bind}:{port}")
    info = model.info()
    logger.info(f"정책 호스트 준비: tcp://{bind}:{port}  {info}")
    poller = zmq.Poller()
    poller.register(sock, zmq.POLLIN)
    n = 0
    try:
        while True:
            if not poller.poll(200):
                continue
            frames = sock.recv_multipart()
            try:
                req = json.loads(frames[0])
                if req.get("kind") == "info":
                    rep = {"ok": True, **info}
                elif req.get("kind") == "infer":
                    names = req["images"]
                    if len(names) != len(frames) - 1:
                        raise ValueError(f"이미지 이름 {len(names)}개, JPEG {len(frames) - 1}개")
                    t0 = time.perf_counter()
                    actions = model.infer(
                        req["state"],
                        dict(zip(names, frames[1:])),
                        req.get("task", ""),
                        int(req.get("step", 0)),
                    )
                    dt = time.perf_counter() - t0
                    rep = {"ok": True, "actions": actions, "infer_s": dt}
                    n += 1
                    if n == 1 or n % 20 == 0:
                        logger.info(f"추론 {n}회째: {dt:.3f} s, 동작 {len(actions)}개")
                else:
                    raise ValueError(f"모르는 요청: {req.get('kind')!r}")
            except Exception as e:  # noqa: BLE001 — 추론 하나가 실패해도 호스트는 계속 산다
                logger.exception("요청 처리 실패")
                rep = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            sock.send(json.dumps(rep).encode())
    except KeyboardInterrupt:
        pass
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        sock.close()
        ctx.term()
