"""UTC quarter-hour probe. Replicas share Redis and a lock-capable SUPPLY_STATE volume."""
import os
import sys
from threading import Event, Thread

import redis
from apscheduler.schedulers.blocking import BlockingScheduler

from .canary_probe import run


class LeaseLost(RuntimeError):
    pass


def scheduled(client, probe=run, ttl=90):
    name = 'supply:canary'
    # redis-py lock uses a unique owner token and atomic Lua compare-and-delete.
    lease = client.lock(name + ':lease', timeout=ttl, thread_local=False)
    if not lease.acquire(blocking=False):
        return False
    stop, lost = Event(), Event()

    def guard():
        if lost.is_set() or not lease.owned():
            raise LeaseLost()

    def renew():
        while not stop.wait(ttl / 3):
            try:
                lease.reacquire()  # atomically refresh only our own lease
            except redis.RedisError:
                lost.set()
                return

    worker = Thread(target=renew, daemon=True)
    worker.start()
    try:
        # A slightly late replica must not count a second round after a fast first one.
        slot = client.time()[0] // 900
        if not client.set(f'{name}:slot:{slot}', '1', nx=True, ex=1800):
            return False
        probe(guard=guard)
        return True
    finally:
        stop.set()
        worker.join()
        try:
            lease.release()
        except redis.exceptions.LockNotOwnedError:
            pass


def tick():
    try:
        with redis.Redis(host=os.getenv('REDIS_HOST', 'supply-redis'), port=int(os.getenv('REDIS_PORT', '6379')),
                         password=os.environ['SUPPLY_REDIS_PASSWORD'], socket_connect_timeout=3, socket_timeout=3) as client:
            scheduled(client)
    except Exception as exc:
        print('scheduled canary failed: ' + type(exc).__name__, file=sys.stderr, flush=True)


if __name__ == '__main__':
    scheduler = BlockingScheduler(timezone='UTC')
    scheduler.add_job(tick, 'cron', minute='*/15', id='supply-canary', max_instances=1, coalesce=True)
    scheduler.start()
