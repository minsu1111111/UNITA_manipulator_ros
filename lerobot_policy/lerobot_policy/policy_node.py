"""policy 노드 — 학습한 정책(SmolVLA, ACT …)으로 로봇을 움직인다. lerobot-rollout / lerobot-record --policy 의 ROS 판.

    robot/joint_states ─┐
    robot/cam/<이름>/…  ├─▶ [policy] ──ZMQ──▶ 정책 호스트 (lerobot env, GPU)
    task/instruction   ─┘       │
                                └──▶ robot/command   (teleop 대신. 둘을 같이 띄우지 말 것. -p output 으로 바꿀 수 있음)

    ros2 run lerobot_policy policy --ros-args -p policy:=UNITAmanipulation/smolvla_color_block_basket \\
        -p task:="Put the yellow block in the yellow basket"
    ros2 run lerobot_policy policy --ros-args -p mock_policy:=true          # 모델 없이 (가짜 정책)

    ros2 param set /policy enabled false                                     # 멈춤 (로봇은 마지막 목표에서 멈춰 있다)
    ros2 topic pub --once /task/instruction std_msgs/msg/String "data: 'Put the blue block in the blue basket'"

정책 호스트는 lerobot env 의 python 으로 띄운다 (hw_bridge 와 같은 방법, robot.env 의 LEROBOT_PY).
어떤 카메라가 필요한지는 호스트가 모델에서 읽어 알려 준다 (학습 때 rename_map 을 썼어도 데이터셋 이름으로).

동작 청크는 action_queue.py 참고. 추론이 느리면(CPU) 로봇은 청크를 다 쓴 뒤 다음 청크가 올 때까지 기다린다.
안전: 한 틱(1/30 s)에 관절마다 max_step(기본 10 도, 그리퍼 10) 이상 움직이지 않게 자른다. robot 노드의 max_rel 과 별개.
"""

import contextlib
import queue
import signal
import threading
import time

import rclpy
from rcl_interfaces.msg import ParameterDescriptor, SetParametersResult
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from sensor_msgs.msg import CompressedImage, JointState
from std_msgs.msg import String

from lerobot_bridge.host_process import HostProcess, host_command
from lerobot_common import qos, topics
from lerobot_common.names import joint_names
from lerobot_common.rig import find_robot_env, parse_env
from lerobot_common.units import from_rad, to_rad

from .action_queue import ActionQueue, clamp_step
from .client import PolicyClient

PKG = "lerobot_policy"


class Policy(Node):
    def __init__(self):
        super().__init__("policy")
        any_num = ParameterDescriptor(dynamic_typing=True)
        p = self.declare_parameter
        self.arm = p("arm", "bi").value
        self.policy_path = p("policy", "").value
        self.mock = bool(p("mock_policy", False).value)
        self.task = p("task", "").value
        device = p("device", "auto").value
        self.fps = float(p("fps", 30.0, any_num).value)
        refill_at = int(p("refill_at", 15).value)
        n_action_steps = int(p("n_action_steps", 0).value)
        self.enabled = bool(p("enabled", True).value)
        spawn_host = bool(p("spawn_host", True).value)
        host = p("host", "127.0.0.1").value
        port = int(p("port", 5560).value)
        self.max_obs_age = float(p("max_obs_age", 0.5, any_num).value)
        self.load_timeout = float(p("load_timeout", 900.0, any_num).value)
        self.infer_timeout = float(p("infer_timeout", 60.0, any_num).value)
        robot_env = p("robot_env", "").value
        mock_latency = float(p("mock_latency", 0.2, any_num).value)
        self.max_step = float(p("max_step", 10.0, any_num).value)
        # safety 노드가 생기면 policy/action 으로 내고 safety 가 robot/command 를 낸다 (TOPICS.md). 지금은 바로 robot/command
        output = p("output", topics.ROBOT_COMMAND).value
        self.add_on_set_parameters_callback(self._on_params)

        self.names = joint_names(self.arm)
        self.queue = ActionQueue(refill_at)
        self.info: dict | None = None
        self.state: tuple[float, dict] | None = None  # (수신 시각, {관절: rad})
        self.images: dict[str, tuple[float, bytes]] = {}
        self.cam_subs = []
        self.stats = {"chunks": 0, "infer_s": 0.0, "rtt_s": 0.0, "skipped": 0, "errors": 0, "clamped": 0}
        self.last_cmd: list[float] | None = None  # 마지막으로 보낸 명령 (lerobot 단위) — max_step 기준
        self._jobs: queue.Queue = queue.Queue()
        self._stop = threading.Event()

        self.pub = self.create_publisher(JointState, output, qos.PUB_STREAM)
        self.create_subscription(JointState, topics.ROBOT_JOINT_STATES, self._on_state, qos.SUB_STREAM)
        self.create_subscription(String, topics.TASK_INSTRUCTION, self._on_task, qos.EVENT)

        # ---- 정책 호스트 ----
        self.host = None
        if spawn_host:
            if self.mock:
                cams = {"bi": "left_wrist,right_wrist"}.get(self.arm, "wrist")
                script, args = "mock_policy_host", [
                    f"--cameras={cams}", f"--action_dim={len(self.names)}", f"--latency={mock_latency}",
                ]  # fmt: skip
            else:
                if not self.policy_path:
                    raise RuntimeError(
                        "policy 파라미터가 비었다: -p policy:=<Hub 이름 또는 로컬 폴더> (모델 없이 시험은 -p mock_policy:=true)"
                    )
                script, args = "policy_host", [f"--policy={self.policy_path}", f"--device={device}"]
            args += [f"--bind={host}", f"--port={port}"]
            if n_action_steps:
                args.append(f"--n_action_steps={n_action_steps}")
            env_path = find_robot_env(robot_env)
            lerobot_py = parse_env(env_path.read_text()).get("LEROBOT_PY", "") if env_path else ""
            cmd = host_command(script, args, lerobot_py, package=PKG)
            self.get_logger().info("정책 호스트: " + " ".join(cmd))
            self.host = HostProcess(cmd)
        self.client = PolicyClient(f"tcp://{host}:{port}")

        threading.Thread(target=self._worker, name="policy_rpc", daemon=True).start()
        self.create_timer(1.0 / self.fps, self._tick)
        self.create_timer(1.0, self._watch)
        self.create_timer(5.0, self._report)
        self._setup_timer = self.create_timer(0.2, self._setup_cameras)
        self.get_logger().info(
            f"정책을 불러오는 중… (처음엔 모델을 받느라 몇 분 걸릴 수 있음)  task={self.task!r}  refill_at={refill_at}"
        )

    # ------------------------------------------------------------------ 구독
    def _on_state(self, msg: JointState):
        self.state = (time.monotonic(), dict(zip(msg.name, msg.position)))

    def _on_image(self, name: str, msg: CompressedImage):
        self.images[name] = (time.monotonic(), bytes(msg.data))

    def _on_task(self, msg: String):
        if msg.data and msg.data != self.task:
            self.task = msg.data
            self.queue.clear()
            self.get_logger().info(f"task 바뀜: {self.task!r}")

    def _on_params(self, params) -> SetParametersResult:
        for prm in params:
            if prm.name == "enabled":
                self.enabled = bool(prm.value)
                self.queue.clear()
                self.get_logger().info("정책 " + ("켬" if self.enabled else "멈춤 (로봇은 마지막 목표 유지)"))
            elif prm.name == "task":
                self.task = str(prm.value)
                self.queue.clear()
                self.get_logger().info(f"task 바뀜: {self.task!r}")
            elif prm.name == "refill_at":
                self.queue.refill_at = int(prm.value)
            elif prm.name == "max_step":
                self.max_step = float(prm.value)
        return SetParametersResult(successful=True)

    def _setup_cameras(self):
        """호스트가 준비되면(info) 모델이 쓰는 카메라 토픽을 구독한다. 실행기 스레드에서 한 번만."""
        if self.info is None:
            return
        self._setup_timer.cancel()
        for name in self.info["image_names"]:
            sub = self.create_subscription(
                CompressedImage,
                topics.robot_camera(name),
                lambda m, n=name: self._on_image(n, m),
                qos.SUB_STREAM,
            )
            self.cam_subs.append(sub)
        i = self.info
        per_chunk = i["chunk"] / self.fps
        self.get_logger().info(
            f"정책 준비: {i['type']} on {i['device']}, 카메라 {i['image_names']}, 동작 {i['action_dim']}x{i['chunk']} "
            f"(= {per_chunk:.2f} s), 추론 {i['infer_s']:.2f} s"
        )
        if i["action_dim"] != len(self.names):
            self.get_logger().error(
                f"정책 동작 {i['action_dim']}차원 ≠ arm:={self.arm} 관절 {len(self.names)}개 — 실행 안 함"
            )
            self.info = {**i, "bad": True}
        elif i["infer_s"] > self.queue.refill_at / self.fps:
            self.get_logger().warn(
                f"추론({i['infer_s']:.2f} s)이 refill_at({self.queue.refill_at}개 = {self.queue.refill_at / self.fps:.2f} s)보다 길다 "
                "→ 청크 사이에 로봇이 멈췄다 간다. GPU 를 쓰거나 -p refill_at 을 키울 것"
            )
        if not self.task:
            self.get_logger().warn(
                "task 가 비었다 — 언어 조건 정책(SmolVLA)이면 -p task:=… 또는 /task/instruction 으로"
            )

    # ------------------------------------------------------------------ 제어 루프
    def _observation(self) -> tuple[list[float], dict[str, bytes]] | None:
        now = time.monotonic()
        if self.state is None or now - self.state[0] > self.max_obs_age:
            return None
        pos = self.state[1]
        if any(n not in pos for n in self.names):
            return None
        imgs = {}
        for name in self.info["image_names"]:
            got = self.images.get(name)
            if got is None or now - got[0] > self.max_obs_age:
                return None
            imgs[name] = got[1]
        return [from_rad(n, pos[n]) for n in self.names], imgs

    def _tick(self):
        if self.info is None or self.info.get("bad") or not self.enabled:
            return
        if self.queue.want_request():
            obs = self._observation()
            if obs is None:
                self.get_logger().warn(
                    "관측이 없거나 오래됨 (robot 노드·카메라 토픽 확인) — 기다리는 중",
                    throttle_duration_sec=5.0,
                )
            else:
                self._jobs.put((self.queue.begin_request(), *obs, self.task))  # ticket.mark = step
        action = self.queue.pop()
        if action is None:
            return
        if self.last_cmd is None:  # 첫 명령은 지금 자세에서부터 제한
            pos = self.state[1] if self.state else {}
            self.last_cmd = [from_rad(n, pos[n]) if n in pos else a for n, a in zip(self.names, action)]
        action, cut = clamp_step(self.last_cmd, action, self.max_step)
        self.stats["clamped"] += cut
        self.last_cmd = action
        cmd = JointState()
        cmd.header.stamp = self.get_clock().now().to_msg()
        cmd.name = list(self.names)
        cmd.position = [to_rad(n, v) for n, v in zip(self.names, action)]
        self.pub.publish(cmd)

    def _worker(self):
        """호스트와의 통신은 전부 이 스레드에서 (REQ 소켓은 스레드 하나만 써야 함)."""
        try:
            self.info = self.client.info(self.load_timeout)
        except Exception as e:  # noqa: BLE001
            if not self._stop.is_set():
                self.get_logger().error(f"정책 호스트에 연결 못 함: {e}")
            return
        while not self._stop.is_set():
            try:
                ticket, state, imgs, task = self._jobs.get(timeout=0.2)
            except queue.Empty:
                continue
            t0 = time.monotonic()
            try:
                rep = self.client.infer(state, imgs, task, self.infer_timeout, step=ticket.mark)
            except Exception as e:  # noqa: BLE001
                self.queue.fail_request(ticket)
                self.stats["errors"] += 1
                if not self._stop.is_set():
                    self.get_logger().error(f"추론 실패: {e}", throttle_duration_sec=5.0)
                    time.sleep(0.5)
                continue
            used, skipped = self.queue.finish_request(ticket, rep["actions"])
            s = self.stats
            s["chunks"] += 1
            s["infer_s"] += rep["infer_s"]
            s["rtt_s"] += time.monotonic() - t0
            s["skipped"] += skipped
            if s["chunks"] == 1:
                self.get_logger().info(f"첫 청크: 동작 {used}개 실행 시작")

    def _watch(self):
        if self.host is not None and self.host.poll() is not None:
            self.get_logger().error(
                f"정책 호스트가 종료됨 (exit {self.host.poll()}) — 위의 호스트 로그를 볼 것"
            )
            self.host = None

    def _report(self):
        s = self.stats
        if not s["chunks"]:
            return
        n = s["chunks"]
        self.get_logger().info(
            f"청크 {n}개, 추론 평균 {s['infer_s'] / n:.2f} s (왕복 {s['rtt_s'] / n:.2f} s), "
            f"앞부분 버림 평균 {s['skipped'] / n:.1f}개, 기다린 틱 {self.queue.starved}, "
            f"max_step 제한 걸린 틱 {s['clamped']}, 실패 {s['errors']}"
        )

    def close(self):
        self._stop.set()
        if self.host is not None:
            self.host.stop(timeout_s=5.0)
        with contextlib.suppress(Exception):
            self.client.close()


def main(args=None):
    rclpy.init(args=args)
    node = None
    try:
        node = Policy()
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    except RuntimeError as e:
        print(f"[policy] {e}")
    finally:
        # launch 에서 Ctrl+C 하면 SIGINT 가 두 번 온다 (터미널 + launch). 정리하는 동안 두 번째는 무시
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        if node is not None:
            node.close()
            with contextlib.suppress(Exception):
                node.destroy_node()
        with contextlib.suppress(Exception):
            rclpy.try_shutdown()


if __name__ == "__main__":
    main()
