"""Scan only the disposable E2E Redis; return a count, never keys or values.

Run in the isolated controller via stdin. Arguments are synthetic markers.
"""
import os
import sys
import redis


def audit(client, needles):
    count = 0
    if not needles or not all(needles):
        raise ValueError('empty privacy check')
    for key in client.scan_iter(count=64):
        kind = client.type(key)
        if kind == b'none':  # short-lived router state
            continue
        if kind == b'string':
            fields = [client.get(key)]
        elif kind == b'hash':
            fields = [item for pair in client.hscan_iter(key) for item in pair]
        elif kind == b'list':
            fields = client.lrange(key, 0, -1)
        elif kind == b'set':
            fields = list(client.sscan_iter(key))
        elif kind == b'zset':
            fields = [item for item, _ in client.zscan_iter(key)]
        elif kind == b'stream':
            fields = [entry for _, values in client.xrange(key) for pair in values.items() for entry in pair]
        else:
            raise ValueError('unrecognized Redis value type; cannot attest privacy')
        if any(n in value for value in [key, *fields] if value is not None for n in needles):
            raise ValueError('privacy marker found in test Redis')
        count += 1
    return count


if __name__ == '__main__':
    with redis.Redis(host='supply-redis', password=os.environ['SUPPLY_REDIS_PASSWORD'], socket_timeout=5) as r:
        print(audit(r, [value.encode() for value in sys.argv[1:]]))
