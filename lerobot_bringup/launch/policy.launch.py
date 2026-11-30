"""정책으로 로봇 움직이기 한 번에 — robot + policy (+ RViz, + 녹화 노드). lerobot-rollout 의 ROS 판.

    ros2 launch lerobot_bringup policy.launch.py policy:=UNITAmanipulation/smolvla_color_block_basket \\
        task:="Put the yellow block in the yellow basket"
    ros2 launch lerobot_bringup policy.launch.py mock:=true mock_policy:=true rviz:=true   # 로봇·모델 없이

    ros2 param set /policy enabled false            # 멈춤 (로봇은 마지막 목표에서 멈춰 있다)
    ros2 topic pub --once /task/instruction std_msgs/msg/String "data: 'Put the blue block in the blue basket'"

인자:
    arm             bi | left | right                (기본 bi)
    mock            true 면 로봇 하드웨어 없이        (기본 false)
    cameras         false 면 카메라 없이              (기본 true. 영상을 보는 정책이면 true 여야 함)
    max_rel         robot 노드의 스텝당 최대 변화(도)  (기본 20)
    policy          Hub 이름 또는 로컬 폴더(…/pretrained_model)
    mock_policy     true 면 가짜 정책 (모델·GPU 없이)  (기본 false)
    task            언어 지시문 (SmolVLA). 학습 때 문장과 똑같이
    device          auto | cuda | cpu                 (기본 auto: GPU 있으면 GPU)
    refill_at       남은 동작이 이만큼이면 다음 청크 요청 (기본 15)
    max_step        policy 노드의 틱당 최대 변화(도, 그리퍼 0~100)  (기본 10)
    enabled         false 면 멈춘 채로 시작            (기본 true) → ros2 param set /policy enabled true
    rviz            true 면 로봇 모델 + RViz          (기본 false)
    record          true 면 녹화 노드도 (정책 실행을 에피소드로 남겨 평가용)  (기본 false)
    experiment_name record 일 때 녹화 폴더 이름

teleop.launch.py 와 같이 띄우지 말 것 — 둘 다 robot/command 를 낸다.
끌 때는 Ctrl+C 한 번. robot 이 꺼지면 토크가 꺼지니 팔을 받칠 것.
"""

import os

from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, OpaqueFunction, SetEnvironmentVariable
from launch.substitutions import Command, LaunchConfiguration
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue
from launch_ros.substitutions import FindPackageShare

ARGS = {
    "arm": "bi",
    "mock": "false",
    "cameras": "true",
    "max_rel": "20",
    "policy": "",
    "mock_policy": "false",
    "task": "",
    "device": "auto",
    "refill_at": "15",
    "max_step": "10",
    "enabled": "true",
    "rviz": "false",
    "record": "false",
    "experiment_name": "",
}


def _true(s: str) -> bool:
    return s.strip().lower() in ("1", "true", "yes", "on")


def model_nodes(arm: str) -> list:
    """robot/joint_states → TF + RViz (teleop.launch.py 와 같음)."""
    model, rviz_cfg = ("bimanual", "bimanual.rviz") if arm == "bi" else ("single", "single.rviz")
    share = FindPackageShare("lerobot_description")
    urdf = Command(["xacro ", share, f"/urdf/so101_{model}.urdf.xacro"])
    return [
        Node(
            package="robot_state_publisher",
            executable="robot_state_publisher",
            parameters=[{"robot_description": ParameterValue(urdf, value_type=str)}],
            remappings=[("joint_states", "robot/joint_states")],
            output="log",
        ),
        Node(
            package="rviz2", executable="rviz2", arguments=["-d", [share, f"/rviz/{rviz_cfg}"]], output="log"
        ),
    ]


def _setup(context):
    a = {k: LaunchConfiguration(k).perform(context) for k in ARGS}
    arm, mock = a["arm"], _true(a["mock"])
    policy_params = {
        "arm": arm,
        "mock_policy": _true(a["mock_policy"]),
        "device": a["device"],
        "refill_at": int(a["refill_at"]),
        "max_step": float(a["max_step"]),
        "enabled": _true(a["enabled"]),
    }
    for k in ("policy", "task"):
        if a[k]:
            policy_params[k] = a[k]
    nodes = [
        Node(
            package="lerobot_bridge",
            executable="robot",
            parameters=[
                {"arm": arm, "mock": mock, "cameras": _true(a["cameras"]), "max_rel": float(a["max_rel"])}
            ],
            output="screen",
            emulate_tty=True,
        ),
        Node(
            package="lerobot_policy",
            executable="policy",
            parameters=[policy_params],
            output="screen",
            emulate_tty=True,
        ),
    ]
    if _true(a["rviz"]):
        nodes += model_nodes(arm)
    if _true(a["record"]):
        params = {k: a[k] for k in ("experiment_name", "task") if a[k]}
        nodes.append(
            Node(package="lerobot_recorder", executable="recorder", parameters=[params], output="screen")
        )
    return nodes


def generate_launch_description():
    return LaunchDescription([
        # conda(base) 가 켜진 셸에서 띄워도 rviz 같은 python 도구가 시스템 python 을 쓰게
        SetEnvironmentVariable("PATH", "/usr/bin:" + os.environ.get("PATH", "")),
        *[DeclareLaunchArgument(k, default_value=v) for k, v in ARGS.items()],
        OpaqueFunction(function=_setup),
    ])  # fmt: skip
