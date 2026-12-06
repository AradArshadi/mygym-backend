"""Verify a candidate two-bucket limiter against a private, disposable Redis instance."""

import hashlib
import hmac
import ipaddress
import math
import secrets
import subprocess
import tempfile
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


ATOMIC_COUNTERS = """
local retry = 0
for slot = 1, #KEYS do
    local count = tonumber(redis.call('GET', KEYS[slot]) or '0')
    local ttl = redis.call('PTTL', KEYS[slot])
    if ttl == -1 then
        return redis.error_reply('counter missing expiration')
    end
    if count >= tonumber(ARGV[slot]) then
        retry = math.max(retry, ttl, 1)
    end
end
if retry > 0 then return {0, retry} end
for slot = 1, #KEYS do
    if redis.call('INCR', KEYS[slot]) == 1 then
        redis.call('PEXPIRE', KEYS[slot], ARGV[3])
    end
end
return {1, 0}
"""


def counter_keys(secret, metadata, account):
    peer = ipaddress.ip_address(metadata['REMOTE_ADDR'])
    if isinstance(peer, ipaddress.IPv6Address) and peer.ipv4_mapped:
        peer = peer.ipv4_mapped
    normalized = unicodedata.normalize('NFKC', account.strip()).casefold()
    return tuple(
        'phase02:{login}:' + hmac.digest(secret, f'{kind}:{value}'.encode(), hashlib.sha256).hex()
        for kind, value in (('peer', peer), ('account', normalized))
    )


def check(socket, script, keys, peer_limit=3, account_limit=2, window_ms=3000):
    try:
        result = subprocess.run(
            ['redis-cli', '-s', str(socket), '--raw', '--eval', str(script), *keys,
             ',', str(peer_limit), str(account_limit), str(window_ms)],
            text=True, capture_output=True, check=True, timeout=2,
        )
        allowed, retry = map(int, result.stdout.split())
        if allowed == 1 and retry == 0:
            return 200, None
        if allowed == 0 and retry > 0:
            return 429, math.ceil(retry / 1000)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return 503, 1


def verify(socket, script, secret):
    first = {'REMOTE_ADDR': '192.0.2.1', 'HTTP_X_FORWARDED_FOR': '198.51.100.1'}
    second = {'REMOTE_ADDR': '192.0.2.2'}
    spoofed = {**first, 'HTTP_X_FORWARDED_FOR': '203.0.113.1', 'HTTP_X_VERCEL_FORWARDED_FOR': '203.0.113.2'}
    primary = counter_keys(secret, first, ' Athlete ')
    assert primary == counter_keys(secret, spoofed, 'ATHLETE')
    assert primary == counter_keys(secret, {**first, 'REMOTE_ADDR': '::ffff:192.0.2.1'}, 'athlete')
    assert counter_keys(secret, second, 'Ａｔｈｌｅｔｅ')[1] == primary[1]
    assert check(socket, script, primary)[0] == 200
    assert check(socket, script, counter_keys(secret, spoofed, 'athlete'))[0] == 200
    denied = check(socket, script, counter_keys(secret, second, 'athlete'))
    assert denied[0] == 429 and 1 <= denied[1] <= 3
    assert check(socket, script, counter_keys(secret, second, 'other'))[0] == 200
    assert check(socket, script, counter_keys(secret, first, 'third'))[0] == 200
    assert check(socket, script, counter_keys(secret, spoofed, 'fourth'))[0] == 429
    assert check(socket, script, counter_keys(secret, second, 'fourth'))[0] == 200

    race_keys = counter_keys(secret, {'REMOTE_ADDR': '192.0.2.3'}, 'race')
    # Each invocation runs a distinct redis-cli process against one atomic operation.
    with ThreadPoolExecutor(max_workers=12) as pool:
        statuses = list(pool.map(lambda _: check(socket, script, race_keys, window_ms=6000)[0], range(24)))
    assert statuses.count(200) == 2 and statuses.count(429) == 22, statuses

    fresh = counter_keys(secret, {'REMOTE_ADDR': '192.0.2.4'}, 'expiry')
    assert check(socket, script, fresh, peer_limit=1, window_ms=1000)[0] == 200
    assert check(socket, script, fresh, peer_limit=1, window_ms=1000) == (429, 1)
    time.sleep(1.05)
    assert check(socket, script, fresh, peer_limit=1, window_ms=1000)[0] == 200
    assert check(socket.with_name('offline.sock'), script, fresh) == (503, 1)


def main():
    with tempfile.TemporaryDirectory(prefix='mygym-redis-') as name:
        directory = Path(name)
        socket = directory / 'redis.sock'
        script = directory / 'counters.lua'
        script.write_text(ATOMIC_COUNTERS, encoding='utf-8')
        with subprocess.Popen(
            ['redis-server', '--port', '0', '--unixsocket', str(socket), '--unixsocketperm', '700',
             '--save', '', '--appendonly', 'no', '--dir', name],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ) as server:
            try:
                for _ in range(100):
                    if socket.exists() or server.poll() is not None:
                        break
                    time.sleep(.025)
                if not socket.exists() or server.poll() is not None:
                    raise RuntimeError('Private Redis instance did not start.')
                verify(socket, script, secrets.token_bytes(32))
            finally:
                server.terminate()
                server.wait(timeout=5)
    print('PASS: shared peer and account counters, 24 concurrent processes, expiry, retry and outage.')


if __name__ == '__main__':
    main()
