"""정책이 낸 동작 청크를 제어 주기(30 Hz)마다 하나씩 꺼내는 큐. ROS 를 import 하지 않는다 (테스트 쉬움).

SmolVLA·ACT 는 한 번 추론에 동작 여러 개(청크, 보통 50개 = 30 Hz 로 1.7 s)를 낸다.
다음 청크는 지금 청크가 refill_at 개 남았을 때 미리 요청한다. 추론하는 동안에도 남은 동작을 계속 실행하므로,
새 청크가 도착했을 때는 "요청한 뒤 이미 실행한 만큼" 앞부분을 버리고 이어 붙인다 (lerobot 원격 추론과 같은 방식).

    추론 시간 < refill_at / fps  : 끊김 없이 이어진다 (GPU)
    추론 시간 > 남은 동작 시간   : 큐가 비면 로봇은 마지막 목표에서 기다린다 → 움직였다 멈췄다 (CPU)
                                   기다린 시간은 버리지 않는다 (그동안 로봇이 안 움직였으므로)
"""

import threading
from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True)
class Ticket:
    """요청 하나. mark = 요청 순간까지 실행한 동작 수, generation = clear() 횟수."""

    mark: int
    generation: int


class ActionQueue:
    def __init__(self, refill_at: int = 15):
        self.refill_at = refill_at
        self._q: deque = deque()
        self._lock = threading.Lock()
        self._executed = 0
        self._generation = 0
        self._pending: Ticket | None = None
        self.starved = 0  # 큐가 비어서 기다린 틱 수 (통계)

    def __len__(self) -> int:
        return len(self._q)

    @property
    def pending(self) -> bool:
        return self._pending is not None

    def want_request(self) -> bool:
        """지금 다음 청크를 요청해야 하나 (요청 중이 아니고, 남은 동작이 refill_at 이하)."""
        with self._lock:
            return self._pending is None and len(self._q) <= self.refill_at

    def begin_request(self) -> Ticket:
        with self._lock:
            self._pending = Ticket(self._executed, self._generation)
            return self._pending

    def finish_request(self, ticket: Ticket, actions: list) -> tuple[int, int]:
        """새 청크로 큐를 바꾼다. 반환: (쓴 동작 수, 버린 동작 수). clear() 이전 요청이면 전부 버린다."""
        with self._lock:
            if self._pending == ticket:
                self._pending = None
            if ticket.generation != self._generation:
                return 0, len(actions)
            skip = self._executed - ticket.mark  # 추론하는 동안 실행된 동작 = 새 청크에서 이미 지난 시간
            new = actions[skip:]
            self._q = deque(new)
            return len(new), min(skip, len(actions))

    def fail_request(self, ticket: Ticket):
        with self._lock:
            if self._pending == ticket:
                self._pending = None

    def pop(self):
        """이번 틱의 동작. 비었으면 None (로봇은 마지막 목표 유지)."""
        with self._lock:
            if not self._q:
                self.starved += 1
                return None
            self._executed += 1
            return self._q.popleft()

    def clear(self):
        """남은 동작을 버리고, 진행 중인 요청의 결과도 버리게 한다 (task 변경·멈춤)."""
        with self._lock:
            self._q.clear()
            self._generation += 1


def clamp_step(prev: list[float], target: list[float], max_step: float) -> tuple[list[float], bool]:
    """한 틱에 관절마다 max_step 이상 움직이지 않게 자른다 (lerobot 단위: 도, 그리퍼 0~100). 0 이하면 그대로.

    청크가 바뀌는 순간 첫 동작이 지금 명령과 멀면(추론이 느리거나 상황이 바뀌어서) 팔이 튄다. 그걸 막는다.
    반환: (자른 목표, 잘렸는지)
    """
    if max_step <= 0:
        return list(target), False
    out, cut = [], False
    for p, t in zip(prev, target):
        d = t - p
        if abs(d) > max_step:
            d = max_step if d > 0 else -max_step
            cut = True
        out.append(p + d)
    return out, cut
