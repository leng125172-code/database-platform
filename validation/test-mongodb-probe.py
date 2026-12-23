"""Exercise the rendered probe in a disposable MongoDB container without host mounts."""
import contextlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))
from test_resource_tuning import RenderedComposeTests


def docker(*args, env=None, timeout=30, check=True):
    return subprocess.run(['docker', *args], check=check, capture_output=True,
                          text=True, timeout=timeout, env=env)


def verify():
    if not __debug__:
        raise RuntimeError('Assertions must be enabled')
    service = RenderedComposeTests().render('mongoDb', {'MONGODB_WIREDTIGER_CACHE_SIZE_GB': '0.25'})['mongodb']
    health = service['healthcheck']
    mode, probe = health['test']
    assert mode == 'CMD-SHELL'
    image = service['image']
    assert '@sha256:' in image
    image_id = docker('image', 'inspect', '--format', '{{.Id}}', image).stdout.strip()
    assert image_id == image.split('@')[1]
    env = dict(os.environ, MONGO_INITDB_ROOT_USERNAME='probe' + secrets.token_hex(6),
               MONGO_INITDB_ROOT_PASSWORD=secrets.token_hex(24))
    marker = 'quit(db.adminCommand("ping").ok ? 0 : 2)'
    assert probe.count(marker) == 1
    slow = probe.replace(marker, 'if (!db.adminCommand("ping").ok) quit(2); sleep(15000)')
    # The sentinel exists only in this disposable container. Let Docker enforce its 8 s limit.
    scheduled = 'if test -f /tmp/slow-probe; then ' + slow + '; else ' + probe + '; fi'
    cid = docker('run', '--rm', '--detach', '--pull=never', '--network=none', '--cpus=2',
                 '--memory=1g', '--memory-swap=1g', '--security-opt=no-new-privileges',
                 '--env', 'MONGO_INITDB_ROOT_USERNAME', '--env', 'MONGO_INITDB_ROOT_PASSWORD',
                 '--health-cmd', scheduled, '--health-interval', health['interval'],
                 '--health-timeout', health['timeout'], '--health-retries', str(health['retries']),
                 '--health-start-period', health['start_period'], image_id, *service['command'], env=env).stdout.strip()
    try:
        def inside(command):
            return docker('exec', cid, 'sh', '-ec', command, check=False).returncode

        def healthy():
            state = docker('inspect', '--format', '{{.State.Health.Status}}', cid).stdout.strip()
            return state == 'healthy'

        deadline = time.monotonic() + 100
        while not healthy():
            assert time.monotonic() < deadline, 'Database did not become healthy'
            time.sleep(2)
        assert inside(probe) == 0
        assert inside('export MONGO_INITDB_ROOT_PASSWORD=invalid; ' + probe) != 0
        assert inside('unset MONGO_INITDB_ROOT_PASSWORD; ' + probe) != 0
        print('Authenticated ping and missing password refusal passed', flush=True)
        # Hold the actual authenticated client open after ping, with the same lock and PID.
        def clients():
            lines = docker('top', cid, '-eo', 'pid,comm,rss').stdout.splitlines()[1:]
            return [int(fields[-1]) for line in lines if (fields := line.split())[1].startswith('mongosh')]

        def launch(command):
            return subprocess.Popen(['docker', 'exec', cid, 'sh', '-ec', command],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        # Control: change only serialization. Cap the trial at three concurrent clients.
        lock = 'flock --nonblock --no-fork /data/db '
        assert slow.count(lock) == 1
        with contextlib.ExitStack() as stack:
            group = [stack.enter_context(launch(slow.replace(lock, ''))) for _ in range(3)]
            deadline = time.monotonic() + 10
            while True:
                rss = clients()
                if len(rss) == 3 and min(rss) > 80000:
                    break
                assert time.monotonic() < deadline and all(child.poll() is None for child in group)
                time.sleep(0.25)
            print('Without lock: 3 concurrent clients, combined RSS KiB', sum(rss), flush=True)
            assert all(child.wait(timeout=25) == 0 for child in group)

        with launch(slow) as child:
            deadline = time.monotonic() + 6
            while inside('flock --nonblock /data/db true') == 0:
                assert time.monotonic() < deadline and child.poll() is None
                time.sleep(0.1)
            time.sleep(2)
            for _ in range(3):
                assert inside(probe) == 1 and child.poll() is None
                assert len(clients()) == 1
            assert child.wait(timeout=22) == 0
        assert inside(probe) == 0
        assert inside('touch /tmp/slow-probe') == 0
        deadline = time.monotonic() + 35
        while True:
            last = json.loads(docker('inspect', '--format', '{{json .State.Health.Log}}', cid).stdout)[-1]
            if last['ExitCode'] == -1 and 'timeout' in last['Output'].lower():
                break
            assert time.monotonic() < deadline, 'Docker did not report a probe timeout'
            time.sleep(0.5)
        assert inside('rm /tmp/slow-probe') == 0
        assert not clients() and inside(probe) == 0
        deadline = time.monotonic() + 25
        while docker('inspect', '--format', '{{.State.Health.FailingStreak}}', cid).stdout.strip() != '0':
            assert time.monotonic() < deadline, 'Automatic probe did not recover'
            time.sleep(1)
        assert healthy()
        print('Docker timeout: no client remained, lock released and automatic check recovered', flush=True)
        events = docker('exec', cid, 'cat', '/sys/fs/cgroup/memory.events').stdout.splitlines()
        assert 'oom_kill 0' in events and 'oom 0' in events
        print(json.dumps({'image': image_id, 'busyRefusals': 3, 'recovered': True, 'oomKills': 0}))
    finally:
        docker('rm', '-f', '-v', cid)


if __name__ == '__main__':
    verify()
