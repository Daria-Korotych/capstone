import httpx
import pytest
import respx

from kv.autoscaler.actions import ActionFailed, Actions

KV_URL = "http://coord:8000"
ASGS = ("asg-a", "asg-b", "asg-c")
SHARD_1, SHARD_2 = "shard-1", "shard-2"
TIMEOUT_S, MIGRATION_TIMEOUT_S, POLL_S = 60.0, 120.0, 5.0
ACCEPTED, CONFLICT, BAD_REQUEST, NO_CONTENT = 202, 409, 400, 204
UP, DOWN = 1, 0


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, s: float) -> None:
        self.now += s


class FakeAsg:
    def __init__(self, events: list, instances_left: list[int] | None = None) -> None:
        self.events = events
        self.instances_left = instances_left or [0]

    def suspend(self, name: str) -> None:
        self.events.append(("suspend", name))

    def set_desired(self, name: str, n: int) -> None:
        self.events.append(("set_desired", name, n))

    def in_service(self, name: str) -> int:
        self.events.append(("in_service", name))
        return (
            self.instances_left.pop(0) if len(self.instances_left) > 1 else self.instances_left[0]
        )


def replica(rid: str, role: str, alive: bool = True) -> dict:
    return {"replica_id": rid, "url": f"http://{rid}", "role": role, "alive": alive}


def shard(sid: str, alive: int) -> dict:
    replicas = [replica(f"{sid}-r{i}", "leader" if i == 0 else "follower") for i in range(alive)]
    return {"shard_id": sid, "replicas": replicas}


def ring(shards: list[str], state: str = "idle", error: str | None = None) -> dict:
    return {"shards": shards, "previous": None, "migration": {"state": state, "error": error}}


def recorder(events: list, label: str, responses: list[httpx.Response | type[Exception]]):
    def respond(request: httpx.Request) -> httpx.Response:
        events.append(label)
        out = responses.pop(0) if len(responses) > 1 else responses[0]
        if isinstance(out, type):
            raise out("timed out", request=request)
        return out

    return respond


@pytest.fixture
def events() -> list:
    return []


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def kv():
    with (
        respx.mock(base_url=KV_URL, assert_all_called=False) as mock,
        httpx.Client(base_url=KV_URL) as client,
    ):
        yield mock, client


def actions(client, asg, clock) -> Actions:
    return Actions(
        client,
        asg,
        ASGS,
        ready_timeout_s=TIMEOUT_S,
        migration_timeout_s=MIGRATION_TIMEOUT_S,
        poll_s=POLL_S,
        sleep=clock.sleep,
        clock=clock,
    )


def route(mock, events, method: str, path: str, *responses: httpx.Response):
    mock.route(method=method, path=path).mock(
        side_effect=recorder(events, f"{method} {path}", list(responses))
    )


def compress(events: list) -> list:
    out = []
    for e in events:
        key = e[0] if isinstance(e, tuple) else e
        if not out or out[-1] != key:
            out.append(key)
    return out


def test_scale_up_order(kv, events, clock):
    mock, client = kv
    asg = FakeAsg(events)
    route(
        mock,
        events,
        "GET",
        "/shards",
        httpx.Response(200, json=[shard(SHARD_1, 3), shard(SHARD_2, 2)]),
        httpx.Response(200, json=[shard(SHARD_1, 3), shard(SHARD_2, 3)]),
    )
    route(
        mock,
        events,
        "GET",
        "/ring",
        httpx.Response(200, json=ring([SHARD_1])),
        httpx.Response(200, json=ring([SHARD_1, SHARD_2], "running")),
        httpx.Response(200, json=ring([SHARD_1, SHARD_2])),
    )
    route(mock, events, "PUT", "/ring", httpx.Response(ACCEPTED, json=ring([SHARD_1, SHARD_2])))

    actions(client, asg, clock).scale_up()

    assert [e for e in events if isinstance(e, tuple) and e[0] == "set_desired"] == [
        ("set_desired", name, UP) for name in ASGS
    ]
    assert compress(events) == [
        "suspend",
        "set_desired",
        "GET /shards",
        "GET /ring",
        "PUT /ring",
        "GET /ring",
    ]
    put = next(c.request for c in mock.calls if c.request.method == "PUT")
    assert put.read() == b'{"shards":["shard-1","shard-2"]}'


def test_scale_up_timeout_raises_and_does_not_touch_ring(kv, events, clock):
    mock, client = kv
    route(mock, events, "GET", "/shards", httpx.Response(200, json=[shard(SHARD_2, 2)]))
    route(mock, events, "PUT", "/ring", httpx.Response(ACCEPTED, json=ring([SHARD_1, SHARD_2])))

    with pytest.raises(ActionFailed, match=SHARD_2):
        actions(client, FakeAsg(events), clock).scale_up()

    assert "PUT /ring" not in events
    assert clock.now >= TIMEOUT_S


def test_scale_down_terminates_only_after_idle(kv, events, clock):
    mock, client = kv
    asg = FakeAsg(events)
    route(
        mock,
        events,
        "GET",
        "/ring",
        httpx.Response(200, json=ring([SHARD_1, SHARD_2])),
        httpx.Response(200, json=ring([SHARD_1], "failed", "leader down")),
    )
    route(mock, events, "PUT", "/ring", httpx.Response(ACCEPTED, json=ring([SHARD_1])))

    with pytest.raises(ActionFailed, match="leader down"):
        actions(client, asg, clock).scale_down()

    assert not [e for e in events if isinstance(e, tuple) and e[0] == "set_desired"]


def test_scale_down_deletes_shard_after_instances_gone(kv, events, clock):
    mock, client = kv
    asg = FakeAsg(events, instances_left=[1, 1, 1, 0])
    route(
        mock,
        events,
        "GET",
        "/ring",
        httpx.Response(200, json=ring([SHARD_1, SHARD_2])),
        httpx.Response(200, json=ring([SHARD_1])),
    )
    route(mock, events, "PUT", "/ring", httpx.Response(ACCEPTED, json=ring([SHARD_1])))
    route(mock, events, "DELETE", f"/shards/{SHARD_2}", httpx.Response(NO_CONTENT))

    actions(client, asg, clock).scale_down()

    assert compress(events) == [
        "GET /ring",
        "PUT /ring",
        "GET /ring",
        "set_desired",
        "in_service",
        f"DELETE /shards/{SHARD_2}",
    ]
    assert ("set_desired", ASGS[0], DOWN) in events
    assert events.count(("in_service", ASGS[0])) > 1


def test_scale_down_works_from_a_failed_scale_up(kv, events, clock):
    mock, client = kv
    route(
        mock,
        events,
        "GET",
        "/ring",
        httpx.Response(200, json=ring([SHARD_1, SHARD_2], "failed", "leader down")),
        httpx.Response(200, json=ring([SHARD_1], "running")),
        httpx.Response(200, json=ring([SHARD_1])),
    )
    route(mock, events, "PUT", "/ring", httpx.Response(ACCEPTED, json=ring([SHARD_1], "running")))
    route(mock, events, "DELETE", f"/shards/{SHARD_2}", httpx.Response(NO_CONTENT))

    actions(client, FakeAsg(events), clock).scale_down()

    assert terminated(events)


def test_put_ring_retries_conflict_until_accepted(kv, events, clock):
    mock, client = kv
    route(mock, events, "GET", "/ring", httpx.Response(200, json=ring([SHARD_1])))
    route(
        mock,
        events,
        "PUT",
        "/ring",
        httpx.Response(CONFLICT, json={"error": "migration_running"}),
        httpx.Response(ACCEPTED, json=ring([SHARD_1])),
    )

    actions(client, FakeAsg(events), clock).rebalance()

    assert events.count("PUT /ring") == 2


def test_put_ring_bad_request_fails(kv, events, clock):
    mock, client = kv
    route(mock, events, "GET", "/ring", httpx.Response(200, json=ring([SHARD_1])))
    error = {"error": "shard_not_ready", "shard": SHARD_1}
    route(mock, events, "PUT", "/ring", httpx.Response(BAD_REQUEST, json=error))

    with pytest.raises(ActionFailed, match="shard_not_ready"):
        actions(client, FakeAsg(events), clock).rebalance()

    assert events.count("PUT /ring") == 1


def terminated(events: list) -> bool:
    return any(isinstance(e, tuple) and e[:1] == ("set_desired",) and e[2] == DOWN for e in events)


def test_scale_down_idle_timeout_uses_migration_timeout_and_keeps_instances(kv, events, clock):
    mock, client = kv
    route(
        mock,
        events,
        "GET",
        "/ring",
        httpx.Response(200, json=ring([SHARD_1, SHARD_2])),
        httpx.Response(200, json=ring([SHARD_1], "running")),
    )
    route(mock, events, "PUT", "/ring", httpx.Response(ACCEPTED, json=ring([SHARD_1])))

    with pytest.raises(ActionFailed, match="not idle"):
        actions(client, FakeAsg(events), clock).scale_down()

    assert clock.now >= MIGRATION_TIMEOUT_S
    assert not terminated(events)


def test_scale_down_conflict_until_deadline_keeps_instances(kv, events, clock):
    mock, client = kv
    route(mock, events, "GET", "/ring", httpx.Response(200, json=ring([SHARD_1, SHARD_2])))
    route(
        mock, events, "PUT", "/ring", httpx.Response(CONFLICT, json={"error": "migration_running"})
    )

    with pytest.raises(ActionFailed, match="migration still running"):
        actions(client, FakeAsg(events), clock).scale_down()

    assert not terminated(events)


def test_scale_down_bad_request_keeps_instances(kv, events, clock):
    mock, client = kv
    route(mock, events, "GET", "/ring", httpx.Response(200, json=ring([SHARD_1, SHARD_2])))
    route(mock, events, "PUT", "/ring", httpx.Response(BAD_REQUEST, json={"error": "empty_ring"}))

    with pytest.raises(ActionFailed, match="empty_ring"):
        actions(client, FakeAsg(events), clock).scale_down()

    assert not terminated(events)


DROP = httpx.ConnectTimeout  # the overloaded coordinator drops or delays a connect


def test_scale_up_survives_transport_errors(kv, events, clock):
    mock, client = kv
    route(mock, events, "GET", "/shards", DROP, httpx.Response(200, json=[shard(SHARD_2, 3)]))
    route(
        mock,
        events,
        "GET",
        "/ring",
        DROP,
        httpx.Response(200, json=ring([SHARD_1])),
        DROP,
        httpx.Response(200, json=ring([SHARD_1, SHARD_2])),
    )
    route(mock, events, "PUT", "/ring", DROP, httpx.Response(ACCEPTED, json=ring([SHARD_1])))

    actions(client, FakeAsg(events), clock).scale_up()

    assert events.count("PUT /ring") == 2


def test_scale_down_survives_transport_errors(kv, events, clock):
    mock, client = kv
    route(
        mock,
        events,
        "GET",
        "/ring",
        DROP,
        httpx.Response(200, json=ring([SHARD_1, SHARD_2])),
        DROP,
        httpx.Response(200, json=ring([SHARD_1])),
    )
    route(mock, events, "PUT", "/ring", DROP, httpx.Response(ACCEPTED, json=ring([SHARD_1])))
    route(mock, events, "DELETE", f"/shards/{SHARD_2}", DROP, httpx.Response(NO_CONTENT))

    actions(client, FakeAsg(events), clock).scale_down()

    assert events.count(f"DELETE /shards/{SHARD_2}") == 2
    assert terminated(events)


@pytest.mark.parametrize("dead", ["GET /ring", "PUT /ring"])
def test_scale_down_unreachable_coordinator_fails_at_deadline_and_keeps_instances(
    kv, events, clock, dead
):
    mock, client = kv
    route(mock, events, "GET", "/ring", httpx.Response(200, json=ring([SHARD_1, SHARD_2])))
    route(mock, events, "PUT", "/ring", httpx.Response(ACCEPTED, json=ring([SHARD_1])))
    method, path = dead.split()
    route(mock, events, method, path, DROP)

    with pytest.raises(ActionFailed, match="ConnectTimeout"):
        actions(client, FakeAsg(events), clock).scale_down()

    assert clock.now >= MIGRATION_TIMEOUT_S
    assert not terminated(events)


def test_scale_up_unreachable_coordinator_fails_at_deadline(kv, events, clock):
    mock, client = kv
    route(mock, events, "GET", "/shards", DROP)

    with pytest.raises(ActionFailed, match="ConnectTimeout"):
        actions(client, FakeAsg(events), clock).scale_up()

    assert clock.now >= TIMEOUT_S
    assert "PUT /ring" not in events
