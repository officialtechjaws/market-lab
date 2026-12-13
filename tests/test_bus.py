import json

import fakeredis

from firm.bus import CHANNEL, LTP_KEY, EventBus


def test_bus_with_redis():
    r = fakeredis.FakeRedis()
    sub = r.pubsub()
    sub.subscribe(CHANNEL)
    sub.get_message(timeout=1)
    bus = EventBus(r)
    seen = []
    bus.listeners.append(seen.append)
    bus.listeners.append(lambda ev: 1 / 0)                  # a broken listener must not break publishing
    ev = bus.publish("bar", {"x": 1}, agent_id="MARKET")
    msg = sub.get_message(timeout=1)
    assert json.loads(msg["data"])["id"] == ev["id"] and seen == [ev]
    bus.set_prices({"SBIN": 512.5})
    assert r.hget(LTP_KEY, "SBIN") == b"512.5"
    assert [e["id"] for e in bus.since(0)] == [1] and bus.since(1) == []


def test_bus_without_redis():
    bus = EventBus.connect("redis://127.0.0.1:1/0")          # unreachable -> in-process only
    assert bus.redis is None
    assert EventBus.connect(None).redis is None
    bus.set_prices({"A": 1.0})
    for i in range(3):
        bus.publish("k", {"i": i})
    assert len(bus.since(0, limit=2)) == 2


class Broken:
    def publish(self, *a):
        raise ConnectionError("down")

    def hset(self, *a, **k):
        raise ConnectionError("down")


def test_bus_survives_redis_errors():
    bus = EventBus(Broken())
    bus.publish("k")
    bus.set_prices({"A": 1.0})
    assert len(bus.since()) == 1
