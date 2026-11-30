# lerobot_policy — 학습한 정책으로 로봇 움직이기 (= `lerobot-rollout`)

LeRobot 으로 학습한 정책(SmolVLA, ACT, pi0 …)을 ROS 노드로 실행한다. 텔레옵에서 리더가 하던 일을 정책이 한다.

```
robot/joint_states ─┐
robot/cam/<이름>/…  ├─▶ [policy 노드] ──ZMQ──▶ [정책 호스트]  lerobot env (python 3.12), GPU 있으면 CUDA
task/instruction   ─┘         │
                              └──▶ robot/command ──▶ [robot 노드] ──▶ 로봇
```

`robot`/`leader` 노드와 같은 구조다. ROS(python 3.10)와 lerobot(python 3.12)은 한 프로세스에 둘 수 없어서,
노드가 정책 호스트를 자식 프로세스로 띄우고 ZMQ 로 관측을 보내 동작을 받는다. 같이 뜨고 같이 꺼진다.

## 실행

**한 번에 (권장)** — robot + policy:

```bash
ros2 launch lerobot_bringup policy.launch.py policy:=UNITAmanipulation/smolvla_color_block_basket task:="Put the yellow block in the yellow basket"
```

**따로** — robot 노드를 먼저 띄운 뒤 (텔레옵과 같은 robot 노드, leader·teleop 은 띄우지 말 것):

```bash
ros2 run lerobot_bridge robot --ros-args -p max_rel:=20
```
```bash
ros2 run lerobot_policy policy --ros-args -p policy:=UNITAmanipulation/smolvla_color_block_basket -p task:="Put the yellow block in the yellow basket"
```

**모델·로봇 없이** (구조 확인, 노드 개발):

```bash
ros2 launch lerobot_bringup policy.launch.py mock:=true mock_policy:=true rviz:=true
```

### 돌리는 동안

```bash
ros2 param set /policy enabled false        # 멈춤 (로봇은 마지막 목표에서 멈춰 있다). true 로 다시 시작
```
```bash
ros2 topic pub --once /task/instruction std_msgs/msg/String "data: 'Put the blue block in the blue basket'"
```

task 를 바꾸면 남은 동작을 버리고 새 지시문으로 다시 추론한다. 나중에 음성(STT) 노드가 이 토픽으로 보내면 말로 시킬 수 있다.

**끄기: Ctrl+C 한 번.** robot 이 꺼지면 토크가 꺼지니 팔을 받칠 것.

## 처음 돌릴 때 확인할 것

1. **task 문장은 학습 때와 한 글자도 다르지 않게.** 데이터셋의 task 를 그대로 복사해서 쓴다.
2. **좌우·카메라 설정이 녹화할 때와 같아야 한다.** `config/robot.env` 의 보드 시리얼·카메라 경로·`CAM_FOURCC=MJPG`,
   캘리브레이션 파일. 좌우가 바뀐 채로 녹화한 데이터로 학습했다면 실행도 그 설정이어야 한다.
3. 처음엔 `max_rel:=20`(robot 노드)과 `max_step` 기본 10 그대로, 손을 전원 가까이에 두고.
4. 노드 로그의 "정책 준비" 줄에서 카메라 이름·추론 시간을 본다. 추론이 `refill_at / 30` 초보다 길면 경고가 나온다.

## 추론 속도와 청크

SmolVLA·ACT 는 한 번 추론에 동작 여러 개(청크, SmolVLA 는 50개 = 30 Hz 로 1.67 s)를 낸다.
노드는 30 Hz 로 하나씩 보내고, 남은 동작이 `refill_at`(기본 15)개가 되면 다음 청크를 미리 요청한다.
새 청크가 오면 추론하는 동안 이미 실행한 만큼 앞부분을 버리고 이어 붙인다 (lerobot 원격 추론과 같은 방식).

| 추론 시간 | 동작 |
|---|---|
| `refill_at / 30` 초보다 짧음 (GPU, SmolVLA 약 0.1~0.3 s) | 끊김 없이 이어진다 |
| 더 김 (CPU) | 청크를 다 쓰면 로봇이 멈춰서 다음 청크를 기다린다 → 움직였다 멈췄다 |

실측 (2026-11, i5-1335U 노트북 CPU, `smolvla_color_block_basket`): 추론 약 16~19 s → 1.7 s 움직이고 16 s 멈춤.
동작이 맞는지 보는 데는 쓸 수 있지만 성공률 평가는 GPU 에서 해야 한다.

## 파라미터 (`-p 이름:=값`)

| 파라미터 | 기본 | 설명 |
|---|---|---|
| `policy` | (필수) | Hub 이름(`UNITAmanipulation/…`) 또는 로컬 폴더(`outputs/train/…/checkpoints/030000/pretrained_model`). 처음엔 받느라 오래 걸림, 인터넷이 없으면 받아 둔 캐시 |
| `task` | (빈 값) | 언어 지시문. 바꿀 수 있음 (`ros2 param set`, `/task/instruction`) |
| `device` | `auto` | `cuda` / `cpu` / `mps`. auto = GPU 있으면 GPU |
| `arm` | `bi` | `bi` / `left` / `right`. 정책의 동작 차원과 관절 수가 같아야 함 |
| `enabled` | `true` | `false` 면 멈춘 채로 시작 |
| `refill_at` | `15` | 남은 동작이 이만큼이면 다음 청크 요청 |
| `max_step` | `10` | 한 틱(1/30 s)에 관절마다 움직일 수 있는 최대 양 (도, 그리퍼 0~100). 청크가 바뀌는 순간 팔이 튀는 걸 막는다. 0 = 끔 |
| `n_action_steps` | `0` | 청크에서 쓸 동작 수 (0 = 모델 설정) |
| `fps` | `30` | 명령 주기 (학습 데이터 fps 와 같게) |
| `max_obs_age` | `0.5` | 관절·카메라가 이보다 오래되면 추론하지 않고 기다림 |
| `output` | `robot/command` | 내보낼 토픽. safety 노드가 생기면 `policy/action` |
| `mock_policy` | `false` | 가짜 정책 (모델·lerobot 없이). `mock_latency` 로 추론 시간 흉내 |
| `spawn_host`, `host`, `port` | `true`, `127.0.0.1`, `5560` | 정책 호스트를 다른 PC(GPU 서버)에서 띄울 때 `spawn_host:=false host:=<그 PC IP>` |
| `robot_env` | (자동) | robot.env 경로 (`LEROBOT_PY` 를 읽음) |

## 지원하는 정책

`predict_action_chunk` 가 있는 lerobot 정책: SmolVLA, ACT, pi0, pi05 등. 확인한 것은 SmolVLA.
관측 기록이 필요한 Diffusion 은 아직 안 된다.

학습 때 `--rename_map` 으로 카메라 이름을 바꿨어도(SmolVLA: `top → camera1` …) 그 정보가 모델의 전처리기에 저장돼 있어서,
노드는 데이터셋 카메라 이름(`top`, `left_wrist`, `right_wrist`)으로 구독하면 된다. 호스트가 모델에서 읽어 알려 준다.

lerobot 버전: 0.6.2 로 학습한 모델도 0.6.1 에서 돈다 (모델에 같이 저장된 tokenizer 를 찾도록 호스트가 모델 폴더에서 실행).

## GPU 가 다른 PC 에 있을 때

로봇 PC 에 GPU 가 없으면 정책 호스트만 GPU PC 에서 띄우고 노드가 붙을 수 있다 (두 PC 모두 이 저장소가 있어야 함).

GPU PC:
```bash
~/miniconda3/envs/lerobot/bin/python ~/ros2_ws/install/lerobot_policy/share/lerobot_policy/hosts/policy_host.py --policy UNITAmanipulation/smolvla_color_block_basket --bind 0.0.0.0 --port 5560
```

로봇 PC:
```bash
ros2 run lerobot_policy policy --ros-args -p spawn_host:=false -p host:=<GPU PC IP> -p task:="Put the yellow block in the yellow basket"
```

영상(JPEG)이 네트워크로 가므로 같은 공유기(유선 권장)에서. 통신은 JSON + JPEG 바이트만 쓴다 (pickle 없음).

## 파일

| 파일 | 내용 |
|---|---|
| `lerobot_policy/policy_node.py` | ROS 노드 |
| `lerobot_policy/action_queue.py` | 청크 큐 (다음 청크 요청 시점, 늦게 온 청크 앞부분 버리기), 틱당 변화 제한. ROS 없이 테스트 |
| `lerobot_policy/client.py` | 정책 호스트 ZMQ 클라이언트 |
| `hosts/policy_host.py` | 실제 정책 (lerobot env). 관측을 데이터셋과 같은 모양으로 만들어 추론 |
| `hosts/mock_policy_host.py` | 가짜 정책 (시스템 python) |
| `hosts/policy_core.py` | 호스트 공용 요청/응답 루프와 프로토콜 |
