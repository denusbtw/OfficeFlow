import asyncio
import threading

from app.core.middleware import ConcurrencyLimitMiddleware


def test_limit_queues_excess_requests_and_lets_probes_through():
    running = peak = 0
    probes = []

    async def app(scope, receive, send):
        nonlocal running, peak
        if scope["path"] == "/readyz":
            probes.append(scope["path"])
            return
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.01)
        running -= 1

    async def main():
        limited = ConcurrencyLimitMiddleware(app, limit=3)
        work = [limited({"type": "http", "path": "/x"}, None, None) for _ in range(12)]
        work.append(limited({"type": "http", "path": "/readyz"}, None, None))
        await asyncio.gather(*work)

    asyncio.run(main())
    assert peak == 3
    assert probes == ["/readyz"]


def test_limit_is_safe_across_event_loops():
    async def app(scope, receive, send):
        await asyncio.sleep(0.02)

    limited = ConcurrencyLimitMiddleware(app, limit=1)

    def one_loop():
        async def main():
            await asyncio.gather(*[limited({"type": "http", "path": "/x"}, None, None)] * 1)

        asyncio.run(main())

    threads = [threading.Thread(target=one_loop, daemon=True) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert not any(t.is_alive() for t in threads)
