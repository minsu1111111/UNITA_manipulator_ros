from lerobot_policy.action_queue import ActionQueue


def chunk(start, n=10):
    return list(range(start, start + n))


def test_first_chunk_and_refill_point():
    q = ActionQueue(refill_at=3)
    assert q.want_request()
    t = q.begin_request()
    assert not q.want_request()  # 요청 중엔 또 안 함
    assert q.pop() is None and q.starved == 1  # 첫 청크 전엔 기다림
    assert q.finish_request(t, chunk(0)) == (10, 0)
    got = [q.pop() for _ in range(7)]
    assert got == list(range(7))
    assert q.want_request()  # 3개 남음 → 다음 요청


def test_skip_actions_executed_during_inference():
    q = ActionQueue(refill_at=4)
    q.finish_request(q.begin_request(), chunk(0))
    for _ in range(6):
        q.pop()
    t = q.begin_request()  # 4개 남은 시점
    q.pop()
    q.pop()  # 추론하는 동안 2개 실행
    used, skipped = q.finish_request(t, chunk(100))
    assert (used, skipped) == (8, 2)
    assert q.pop() == 102  # 새 청크의 0,1 번은 이미 지난 시간


def test_waiting_time_is_not_skipped():
    """큐가 비어 기다린 동안은 로봇이 안 움직였으니 버리지 않는다 (느린 CPU 추론)."""
    q = ActionQueue(refill_at=0)
    q.finish_request(q.begin_request(), chunk(0, 2))
    q.pop()
    q.pop()
    t = q.begin_request()
    for _ in range(50):
        assert q.pop() is None
    assert q.finish_request(t, chunk(100)) == (10, 0)
    assert q.pop() == 100


def test_clear_discards_inflight_result():
    q = ActionQueue(refill_at=2)
    t = q.begin_request()
    q.clear()  # task 변경 / 멈춤
    assert q.finish_request(t, chunk(0)) == (0, 10)
    assert len(q) == 0 and q.want_request()


def test_fail_allows_retry():
    q = ActionQueue()
    t = q.begin_request()
    q.fail_request(t)
    assert q.want_request()


def test_clamp_step():
    from lerobot_policy.action_queue import clamp_step

    out, cut = clamp_step([0.0, 0.0, 50.0], [3.0, -40.0, 50.5], 10.0)
    assert out == [3.0, -10.0, 50.5] and cut
    assert clamp_step([0.0], [100.0], 0.0) == ([100.0], False)  # 0 = 끔
