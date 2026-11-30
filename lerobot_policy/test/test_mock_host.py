"""mock 정책 호스트를 실제로 띄워 ZMQ 프로토콜을 시험한다 (lerobot 불필요)."""

import socket
import subprocess
import sys
from pathlib import Path

import pytest
from lerobot_policy.client import PolicyClient

HOSTS = Path(__file__).resolve().parents[1] / "hosts"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def host():
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, str(HOSTS / "mock_policy_host.py"), f"--port={port}", "--latency=0", "--chunk=5"]
    )
    client = PolicyClient(f"tcp://127.0.0.1:{port}")
    yield client
    client.close()
    proc.terminate()
    proc.wait(5)


def test_info_and_infer(host):
    info = host.info(timeout_s=10)
    assert info["image_names"] == ["left_wrist", "right_wrist"]
    assert info["action_dim"] == 12 and info["chunk"] == 5
    state = [float(i) for i in range(12)]
    rep = host.infer(state, {"left_wrist": b"x", "right_wrist": b"y"}, "task", timeout_s=10)
    assert len(rep["actions"]) == 5 and len(rep["actions"][0]) == 12
    assert max(abs(a - s) for a, s in zip(rep["actions"][0], state)) <= 5.0  # 처음 자세 ±amp
    assert rep["actions"][1][5] == state[5]  # 그리퍼는 그대로


def test_error_is_reported_and_host_survives(host):
    host.info(timeout_s=10)
    with pytest.raises(RuntimeError, match="카메라"):
        host.infer([0.0] * 12, {"left_wrist": b"x"}, "", timeout_s=10)
    rep = host.infer([0.0] * 12, {"left_wrist": b"x", "right_wrist": b"y"}, "", timeout_s=10)
    assert len(rep["actions"]) == 5
