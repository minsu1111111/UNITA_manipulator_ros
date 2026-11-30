#!/usr/bin/env python3
"""정책 호스트 — 학습한 lerobot 정책(SmolVLA, ACT, pi0 …)을 불러 추론한다. lerobot env(python 3.12)에서 돈다.

ROS 의 policy 노드가 띄운다. 손으로 띄우면 다른 PC(GPU 서버)에서 돌리고 노드는 spawn_host:=false 로 붙을 수도 있다:
    python policy_host.py --policy UNITAmanipulation/smolvla_color_block_basket --bind 0.0.0.0 --port 5560

입력은 데이터셋과 같은 모양으로 만든다 (lerobot_dataset/convert 와 dataset_writer 를 거꾸로):
    observation.state            관절값 (lerobot 단위, 데이터셋 순서)
    observation.images.<이름>    JPEG → RGB → float [0,1] CHW   (이름 = 데이터셋 카메라 이름: top, left_wrist …)
    task                         언어 지시문 (SmolVLA 같은 언어 조건 정책)
학습할 때 쓴 카메라 이름 바꾸기(--rename_map)는 모델의 전처리기 안에 저장돼 있어서 여기서 따로 할 일은 없다.

predict_action_chunk 가 있는 정책만 된다 (SmolVLA, ACT, pi0/pi05 등). 관측 기록이 필요한 Diffusion 은 아직 안 된다.
"""

import argparse
import logging
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from policy_core import serve  # noqa: E402

logger = logging.getLogger("policy_host")
IMG_PREFIX = "observation.images."


def resolve_local(policy: str) -> Path:
    """로컬 폴더면 그대로, 아니면 Hugging Face Hub 에서 받는다. 인터넷이 없으면 이미 받아 둔 캐시를 쓴다."""
    p = Path(policy).expanduser()
    if p.is_dir():
        return p.resolve()
    from huggingface_hub import snapshot_download

    logger.info(f"Hub 에서 확인 중: {policy}")
    try:
        return Path(snapshot_download(policy))
    except Exception as e:  # noqa: BLE001 — 네트워크 없음 등
        logger.warning(f"Hub 에 연결 못 함 ({type(e).__name__}) → 받아 둔 캐시를 쓴다")
        return Path(snapshot_download(policy, local_files_only=True))


class LerobotPolicy:
    def __init__(self, policy: str, device: str, n_action_steps: int):
        import torch
        from lerobot.configs.policies import PreTrainedConfig
        from lerobot.policies.factory import get_policy_class, make_pre_post_processors

        self.torch = torch
        local = resolve_local(policy)
        # lerobot 0.6.2 로 저장한 모델은 전처리기가 tokenizer 를 모델 폴더 안의 상대 경로("tokenizer")로 적는다.
        # 0.6.1 은 그 경로를 현재 폴더 기준으로 찾으므로 모델 폴더로 옮겨 둔다 (0.6.2 에서도 문제없음)
        os.chdir(local)
        if device == "auto":
            if torch.cuda.is_available():
                device = "cuda"
            elif torch.backends.mps.is_available():
                device = "mps"
            else:
                device = "cpu"
        t0 = time.perf_counter()
        cfg = PreTrainedConfig.from_pretrained(local)
        cfg.device = device
        self.policy = get_policy_class(cfg.type).from_pretrained(local, config=cfg)
        self.policy.to(device)
        self.policy.eval()
        self.pre, self.post = make_pre_post_processors(
            cfg, pretrained_path=str(local), preprocessor_overrides={"device_processor": {"device": device}}
        )
        self.cfg, self.device = cfg, device
        if not hasattr(self.policy, "predict_action_chunk"):
            raise RuntimeError(f"{cfg.type} 정책에는 predict_action_chunk 가 없다")

        # 정책이 받는 카메라 → 데이터셋 카메라 이름 (학습 때 rename_map 을 썼으면 거꾸로 찾는다)
        rename = {}
        for step in getattr(self.pre, "steps", []):
            rename.update(getattr(step, "rename_map", None) or {})
        back = {v: k for k, v in rename.items()}
        self.image_names = [back.get(k, k).removeprefix(IMG_PREFIX) for k in cfg.image_features]
        self.action_dim = int(cfg.output_features["action"].shape[0])
        self.chunk = int(n_action_steps or getattr(cfg, "n_action_steps", 0) or getattr(cfg, "chunk_size", 1))
        logger.info(
            f"{cfg.type} 불러옴 ({time.perf_counter() - t0:.1f} s, {device}): {local}\n"
            f"  카메라 {self.image_names}, 동작 {self.action_dim}차원 x {self.chunk}개"
        )
        self.infer_s = self._warmup()

    def _warmup(self) -> float:
        """첫 추론은 느리다(CUDA 초기화 등). 미리 한 번 돌려 두고 두 번째 시간을 잰다."""
        import cv2
        import numpy as np

        state = [0.0] * self.action_dim
        jpg = cv2.imencode(".jpg", np.zeros((240, 320, 3), np.uint8))[1].tobytes()
        images = dict.fromkeys(self.image_names, jpg)
        dt = 0.0
        for _ in range(2):
            t0 = time.perf_counter()
            self.infer(state, images, "warmup")
            dt = time.perf_counter() - t0
        logger.info(f"추론 시간 {dt:.3f} s (동작 {self.chunk}개 = {self.chunk / 30:.2f} s 분량 @30fps)")
        return dt

    def info(self) -> dict:
        return {
            "type": self.cfg.type,
            "device": self.device,
            "image_names": self.image_names,
            "action_dim": self.action_dim,
            "chunk": self.chunk,
            "infer_s": self.infer_s,
        }

    def infer(
        self, state: list[float], images: dict[str, bytes], task: str, step: int = 0
    ) -> list[list[float]]:
        import cv2
        import numpy as np

        torch = self.torch
        missing = [n for n in self.image_names if n not in images]
        if missing:
            raise ValueError(f"카메라 {missing} 가 없다 (받은 것: {sorted(images)})")
        obs = {"observation.state": torch.tensor(state, dtype=torch.float32)}
        for name in self.image_names:
            bgr = cv2.imdecode(np.frombuffer(images[name], np.uint8), cv2.IMREAD_COLOR)
            rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)  # dataset_writer 와 같은 RGB
            obs[IMG_PREFIX + name] = torch.from_numpy(rgb).permute(2, 0, 1).float().div(255.0)
        obs["task"] = task
        with torch.inference_mode():
            batch = self.pre(obs)
            chunk = self.policy.predict_action_chunk(batch)[:, : self.chunk]  # (1, T, D), 정규화된 값
            actions = self.post(chunk)
        return actions.squeeze(0).float().cpu().numpy().tolist()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument(
        "--policy", required=True, help="Hub 이름(UNITAmanipulation/…) 또는 로컬 폴더(…/pretrained_model)"
    )
    ap.add_argument("--device", default="auto", help="auto | cuda | cpu | mps")
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5560)
    ap.add_argument("--n_action_steps", type=int, default=0, help="청크에서 쓸 동작 수 (0 = 모델 설정)")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="[policy_host] %(message)s")
    for noisy in ("httpx", "httpcore", "huggingface_hub", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    try:
        model = LerobotPolicy(args.policy, args.device, args.n_action_steps)
    except KeyboardInterrupt:
        return
    serve(model, bind=args.bind, port=args.port)


if __name__ == "__main__":
    main()
