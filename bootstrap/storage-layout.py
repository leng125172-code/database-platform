#!/usr/bin/env python3
"""Pinned database storage locations. Never evaluate the private environment."""
import argparse
import contextlib
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import time
import uuid

sys.dont_write_bytecode = True
REPOSITORY = Path(__file__).resolve().parents[1]
CONFIGURATION = Path('/etc/database-platform/storage-layout.json')
CONFIG_OWNER = 0
MOUNTINFO = Path('/proc/self/mountinfo')
FDINFO = Path('/proc/self/fdinfo')
UDEV = Path('/run/udev/data')
DEFAULTS = {'runtimeRoot': '/dataNvme/DockerData', 'backupRoot': '/data/DockerData'}
MODES = ('separate-filesystems', 'local-retention')
UUID = re.compile(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\Z')
DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
LIBC = ctypes.CDLL(None, use_errno=True)
ENGINES = ('sqlServer', 'postgres', 'mariaDb', 'mongoDb', 'valkey', 'valkey72')
DIRECTORIES = {
    'runtime': tuple(path for engine in ENGINES for path in (engine, engine + '/data', engine + '/logs')),
    'backup': tuple(path for engine in ENGINES for path in (engine, engine + '/backup')) + ('authentik',),
}
DIRECTORY_KEYS = {kind + '/' + name for kind, names in DIRECTORIES.items() for name in names}
DATA_KEYS = {'runtime/' + engine + '/data' for engine in ENGINES}


def is_ready(value):
    return set(value['directoryInodes']) == DIRECTORY_KEYS and all(v is not None for v in value['namespaceInodes'].values())


class Rejected(ValueError):
    pass


def require(value, code='DB_STORAGE_INVALID'):
    if not value: raise Rejected(code)


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result)
        result[key] = value
    return result


def overlaps(a, b):
    return a == b or a.startswith(b + '/') or b.startswith(a + '/')


def path(value, *, root=False):
    require(isinstance(value, str) and len(value.encode()) <= 2048)
    pattern = r'/(?:[A-Za-z0-9._-]+/)*[A-Za-z0-9._-]+' if root else r'/(?:[A-Za-z0-9._-]+/)+[A-Za-z0-9._-]+'
    require(value == '/' and root or re.fullmatch(pattern, value))
    require(all(p not in ('.', '..') for p in value.split('/')))
    require(str(Path(value).resolve(strict=False)) == value, 'DB_STORAGE_ALIAS')
    return value


def roots(value, repository):
    for key in DEFAULTS:
        selected = path(value[key])
        for forbidden in ('/bin', '/boot', '/dev', '/etc', '/home', '/lib', '/lib64', '/proc', '/root', '/run',
                          '/sbin', '/sys', '/tmp', '/usr', '/var/tmp', '/var/log', '/var/lib/docker', '/var/lib/containerd'):
            require(not overlaps(selected, forbidden))
        require(not overlaps(selected, str(repository)), 'DB_STORAGE_SOURCE_OVERLAP')
    require(not overlaps(value['runtimeRoot'], value['backupRoot']), 'DB_STORAGE_OVERLAP')
    return value


def read_file(file, owners, *, public=False, limit=65536):
    try: fd = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError: return None
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid in owners and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) in ((0o600, 0o644) if public else (0o400, 0o600))
                and 0 < info.st_size <= limit, 'DB_STORAGE_METADATA_UNSAFE')
        require(str(file.parent.resolve(strict=True)) == str(file.parent), 'DB_STORAGE_ALIAS')
        raw = os.read(fd, limit + 1)
        after = os.fstat(fd)
        require(len(raw) == info.st_size and (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns) ==
                (after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns), 'DB_STORAGE_METADATA_CHANGED')
        return raw
    finally: os.close(fd)


def environment(repository, filename='.env', keys=('NVME_DATA_ROOT', 'HDD_DATA_ROOT')):
    repository = Path(repository)
    # Read-only installation planning may precede creation of the checkout.
    # A registered repository is still required to exist by profile/selection.
    if not os.path.lexists(repository): return None
    raw = read_file(repository / filename, {0, repository.stat().st_uid})
    if raw is None: return None
    found = {}
    for line in raw.decode('utf-8').splitlines():
        if not line.strip() or line.lstrip().startswith('#'): continue
        key, separator, value = line.partition('=')
        if key in keys:
            require(separator and key not in found, 'DB_STORAGE_ENV_INVALID')
            found[key] = path(value)
    require(set(found) == set(keys), 'DB_STORAGE_ENV_INVALID')
    return found


def profile(configuration=CONFIGURATION):
    raw = read_file(configuration, {CONFIG_OWNER}, public=True, limit=8192)
    if raw is None: return None
    parent = configuration.parent.stat(follow_symlinks=False)
    require(stat.S_ISDIR(parent.st_mode) and parent.st_uid == CONFIG_OWNER and not parent.st_mode & 0o022, 'DB_STORAGE_METADATA_UNSAFE')
    value = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(value, dict) and set(value) == {'schemaVersion', 'repository', 'runtimeRoot', 'backupRoot', 'mode', 'runtime', 'backup', 'namespaceInodes', 'directoryInodes', 'authentikInitialized'})
    require(type(value['schemaVersion']) is int and value['schemaVersion'] == 1 and value['mode'] in MODES)
    repository = path(value['repository']); require(repository == str(Path(repository).resolve(strict=True)))
    roots(value, repository)
    for key in ('runtime', 'backup'):
        facts = value[key]
        require(isinstance(facts, dict) and set(facts) == {'mountPoint', 'filesystemUuid'})
        path(facts['mountPoint'], root=True)
        require(isinstance(facts['filesystemUuid'], str) and UUID.fullmatch(facts['filesystemUuid']))
        require(facts['mountPoint'] == '/' or value[key + 'Root'] == facts['mountPoint']
                or value[key + 'Root'].startswith(facts['mountPoint'] + '/'))
    pins = value['namespaceInodes']
    require(isinstance(pins, dict) and set(pins) == {'runtime', 'backup'})
    require(all(v is None or type(v) is int and 0 < v < 2**64 for v in pins.values()))
    directories = value['directoryInodes']
    require(isinstance(directories, dict) and set(directories) <= DIRECTORY_KEYS)
    require(all(type(v) is int and 0 < v < 2**64 for v in directories.values()))
    require(all(pins[key.split('/', 1)[0]] is not None for key in directories))
    require(type(value['authentikInitialized']) is bool)
    require(not value['authentikInitialized'] or is_ready(value))
    if value['mode'] == 'separate-filesystems':
        require(value['runtime']['filesystemUuid'] != value['backup']['filesystemUuid'], 'DB_STORAGE_SEPARATE_FILESYSTEMS_REQUIRED')
    return value


def selection(repository=REPOSITORY, runtime=None, backup=None, mode=None, *, configuration=CONFIGURATION,
              allow_missing_repository=False):
    repository = Path(repository)
    pinned = profile(configuration)
    require(str(repository.resolve(strict=not allow_missing_repository or pinned is not None)) == str(repository), 'DB_STORAGE_ALIAS')
    if pinned is not None: require(pinned['repository'] == str(repository), 'DB_STORAGE_REPOSITORY_CHANGED')
    env = environment(repository)
    require(env is not None or pinned is None or not is_ready(pinned), 'DB_STORAGE_ENVIRONMENT_MISSING')
    existing = dict(runtimeRoot=env['NVME_DATA_ROOT'], backupRoot=env['HDD_DATA_ROOT']) if env else None
    selected = {'runtimeRoot': runtime if runtime is not None else (pinned or existing or DEFAULTS)['runtimeRoot'],
                'backupRoot': backup if backup is not None else (pinned or existing or DEFAULTS)['backupRoot'],
                'mode': mode if mode is not None else (pinned['mode'] if pinned else MODES[0])}
    roots(selected, repository); require(selected['mode'] in MODES)
    if existing: require(all(existing[k] == selected[k] for k in DEFAULTS), 'DB_STORAGE_ENV_CONFLICT')
    if pinned: require(all(pinned[k] == selected[k] for k in selected), 'DB_STORAGE_MIGRATION_REQUIRED')
    return selected, pinned


def open_directory(parent, name, *, cross_mount=False, metadata_only=False):
    # Linux openat2: fixed, relative, no symlink/magic-link, bounded to parent.
    class How(ctypes.Structure):
        _fields_ = [('flags', ctypes.c_ulonglong), ('mode', ctypes.c_ulonglong), ('resolve', ctypes.c_ulonglong)]
    require(name and not name.startswith('/') and '..' not in name.split('/'))
    flags = os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC if metadata_only else DIR
    how = How(flags, 0, 0x08 | 0x02 | 0x04 | (0 if cross_mount else 0x01))
    fd = LIBC.syscall(437, parent, os.fsencode(name), ctypes.byref(how), ctypes.sizeof(how))
    if fd < 0: raise OSError(ctypes.get_errno(), 'DB_STORAGE_DIRECTORY_UNSAFE')
    return fd


def absolute_directory(value):
    slash = os.open('/', DIR)
    if value == '/': return slash
    try: return open_directory(slash, value.lstrip('/'), cross_mount=True)
    finally: os.close(slash)


def observe(root):
    ancestor = Path(root)
    while True:
        try: fd = absolute_directory(str(ancestor)); break
        except FileNotFoundError:
            require(ancestor != ancestor.parent); ancestor = ancestor.parent
    try:
        info = os.fstat(fd)
        result = subprocess.run(['/usr/bin/findmnt', '--kernel', '--json', '--target', str(ancestor),
                                 '--output', 'TARGET,FSTYPE,UUID,MAJ:MIN'], capture_output=True, timeout=5,
                                env={'PATH': '/usr/bin:/bin', 'LANG': 'C'}, cwd='/')
        require(result.returncode == 0 and len(result.stdout) <= 65536, 'DB_STORAGE_MOUNT_UNAVAILABLE')
        entries = json.loads(result.stdout, object_pairs_hook=unique).get('filesystems')
        require(isinstance(entries, list) and len(entries) == 1, 'DB_STORAGE_MOUNT_UNAVAILABLE')
        value = entries[0]; mount = path(value.get('target'), root=True); identifier = value.get('uuid')
        require(value.get('fstype') in ('ext4', 'xfs') and isinstance(identifier, str) and UUID.fullmatch(identifier), 'DB_STORAGE_FILESYSTEM_UNSUPPORTED')
        require(value.get('maj:min') == f'{os.major(info.st_dev)}:{os.minor(info.st_dev)}', 'DB_STORAGE_MOUNT_CHANGED')
        require(mount == '/' or root == mount or root.startswith(mount + '/'), 'DB_STORAGE_MOUNT_CHANGED')
        pinned = absolute_directory(mount)
        try: require(os.fstat(pinned).st_dev == info.st_dev, 'DB_STORAGE_MOUNT_CHANGED')
        finally: os.close(pinned)
        return {'mountPoint': mount, 'filesystemUuid': identifier}
    finally: os.close(fd)


def persistent_mount(mount):
    if mount == '/': return
    escaped = subprocess.run(['/usr/bin/systemd-escape', '--path', '--suffix=mount', mount], capture_output=True, timeout=5,
                             env={'PATH': '/usr/bin:/bin', 'LANG': 'C'}, cwd='/')
    require(escaped.returncode == 0 and len(escaped.stdout) <= 4096, 'DB_STORAGE_MOUNT_UNIT_REQUIRED')
    unit = escaped.stdout.decode('ascii').strip()
    require(re.fullmatch(r'[A-Za-z0-9_.\\-]+\.mount', unit), 'DB_STORAGE_MOUNT_UNIT_REQUIRED')
    loaded = subprocess.run(['/usr/bin/systemctl', 'show', unit, '--property=FragmentPath', '--value'], capture_output=True, timeout=5,
                            env={'PATH': '/usr/bin:/bin', 'LANG': 'C'}, cwd='/')
    require(loaded.returncode == 0 and len(loaded.stdout) <= 8192, 'DB_STORAGE_MOUNT_UNIT_REQUIRED')
    fragment = loaded.stdout.decode('utf-8').strip()
    allowed = [base + '/' + unit for base in ('/run/systemd/generator', '/run/systemd/generator.early',
               '/run/systemd/generator.late', '/etc/systemd/system', '/usr/lib/systemd/system', '/lib/systemd/system')]
    require(fragment in allowed, 'DB_STORAGE_MOUNT_UNIT_REQUIRED')
    resolved = Path(fragment).resolve(strict=True)
    require(str(resolved) in allowed, 'DB_STORAGE_MOUNT_UNIT_REQUIRED')
    require(read_file(resolved, {0}, public=True) is not None, 'DB_STORAGE_MOUNT_UNIT_REQUIRED')


def directory_inodes(value):
    result = {}
    for kind, names in DIRECTORIES.items():
        try: root = absolute_directory(value[kind + 'Root'])
        except FileNotFoundError: continue
        try:
            for name in names:
                try: child = open_directory(root, name, metadata_only=True)
                except FileNotFoundError: continue
                try: result[kind + '/' + name] = os.fstat(child).st_ino
                finally: os.close(child)
        finally: os.close(root)
    return result


def attest_namespace(value, kind, descriptor):
    """Prove the pinned filesystem subtree inside a service mount namespace.

    ProtectSystem=strict and ReadWritePaths create additional bind mounts.
    Their target names may differ from the original persistent mount, but their
    filesystem-relative source, UUID and opened namespace must remain exact.
    """
    root = value[kind + 'Root']; approved = value[kind]['mountPoint']
    require(os.readlink('/proc/self/fd/' + str(descriptor)) == root, 'DB_STORAGE_NAMESPACE_CHANGED')
    with (FDINFO / str(descriptor)).open(encoding='ascii') as stream: identity = stream.read(4097)
    ids = re.findall(r'(?m)^mnt_id:\s+([0-9]+)$', identity)
    require(len(identity) <= 4096 and len(ids) == 1, 'DB_STORAGE_MOUNT_CHANGED')
    with MOUNTINFO.open(encoding='utf-8') as stream: raw = stream.read(1024 * 1024 + 1)
    require(len(raw) <= 1024 * 1024, 'DB_STORAGE_MOUNT_CHANGED')
    rows = [row.split() for row in raw.splitlines() if row.startswith(ids[0] + ' ')]
    require(len(rows) == 1 and len(rows[0]) >= 10 and '-' in rows[0], 'DB_STORAGE_MOUNT_CHANGED')
    row = rows[0]; separator = row.index('-')
    require(separator >= 6 and separator + 3 < len(row) and row[separator + 1] in ('ext4', 'xfs'),
            'DB_STORAGE_FILESYSTEM_UNSUPPORTED')
    info = os.fstat(descriptor); device = f'{os.major(info.st_dev)}:{os.minor(info.st_dev)}'
    require(stat.S_ISDIR(info.st_mode) and row[2] == device, 'DB_STORAGE_MOUNT_CHANGED')
    source, mount = (re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), part) for part in row[3:5])
    for part in (source, mount):
        require(part.startswith('/') and os.path.normpath(part) == part
                and not any(ord(c) < 32 for c in part), 'DB_STORAGE_MOUNT_CHANGED')
    beneath = lambda child, parent: child == parent or child.startswith(parent.rstrip('/') + '/')
    require(beneath(root, mount) and beneath(root, approved), 'DB_STORAGE_MOUNT_CHANGED')
    require(str(PurePosixPath(source) / os.path.relpath(root, mount)) ==
            str(PurePosixPath('/') / os.path.relpath(root, approved)), 'DB_STORAGE_MOUNT_CHANGED')
    directory = absolute_directory(str(UDEV))
    try:
        parent = os.fstat(directory)
        require(parent.st_uid == CONFIG_OWNER and not parent.st_mode & 0o022, 'DB_STORAGE_DEVICE_METADATA_UNSAFE')
        fd = os.open('b' + device, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        try:
            metadata = os.fstat(fd)
            require(stat.S_ISREG(metadata.st_mode) and metadata.st_uid == CONFIG_OWNER and metadata.st_nlink == 1
                    and not metadata.st_mode & 0o022 and 0 < metadata.st_size <= 65536, 'DB_STORAGE_DEVICE_METADATA_UNSAFE')
            data = os.read(fd, 65537)
            require(len(data) == metadata.st_size, 'DB_STORAGE_DEVICE_METADATA_UNSAFE')
            lines = data.decode('utf-8').splitlines()
            require([line for line in lines if line.startswith('E:ID_FS_UUID=')] ==
                    ['E:ID_FS_UUID=' + value[kind]['filesystemUuid']]
                    and lines.count('E:ID_FS_USAGE=filesystem') == 1, 'DB_STORAGE_DEVICE_CHANGED')
        finally: os.close(fd)
    finally: os.close(directory)


def attest(value, *, prepared=False):
    require(not prepared or is_ready(value), 'DB_STORAGE_PREPARATION_REQUIRED')
    for kind in ('runtime', 'backup'):
        persistent_mount(value[kind]['mountPoint'])
        inode = value['namespaceInodes'][kind]
        require(inode is not None or not prepared, 'DB_STORAGE_PREPARATION_REQUIRED')
        if inode is not None:
            fd = absolute_directory(value[kind + 'Root'])
            try:
                require(os.fstat(fd).st_ino == inode, 'DB_STORAGE_NAMESPACE_CHANGED')
                attest_namespace(value, kind, fd)
            finally: os.close(fd)
        else:
            # Bootstrap still discovers the persistent mount before creating
            # any namespace; no fallback discovery is allowed for pinned data.
            require(observe(value[kind + 'Root']) == value[kind], 'DB_STORAGE_DEVICE_CHANGED')
    if value['mode'] == 'separate-filesystems':
        require(value['runtime']['filesystemUuid'] != value['backup']['filesystemUuid'], 'DB_STORAGE_SEPARATE_FILESYSTEMS_REQUIRED')

    actual = directory_inodes(value)
    require(all(actual.get(k) == v for k, v in value['directoryInodes'].items()), 'DB_STORAGE_DIRECTORY_CHANGED')


def authentik_root(repository, value, *, initialized=False):
    expected = value['backupRoot'] + '/authentik'
    app = Path(repository) / 'authentik'
    current = None
    try: info = app.stat(follow_symlinks=False)
    except FileNotFoundError: pass
    else:
        require(stat.S_ISDIR(info.st_mode) and app.resolve(strict=True) == app, 'DB_STORAGE_ALIAS')
        current = environment(app, keys=('AUTHENTIK_DATA_ROOT',))
    if current: require(current['AUTHENTIK_DATA_ROOT'] == expected, 'DB_STORAGE_AUTHENTIK_CONFLICT')
    else:
        require(not initialized and not os.path.lexists(Path(expected) / 'data'), 'DB_STORAGE_AUTHENTIK_ENVIRONMENT_MISSING')
    return expected


def plan(repository=REPOSITORY, runtime=None, backup=None, mode=None, *, configuration=CONFIGURATION, initialize_existing=False):
    selected, pinned = selection(repository, runtime, backup, mode, configuration=configuration,
                                 allow_missing_repository=True)
    authentik_root(repository, selected, initialized=bool(pinned and pinned['authentikInitialized']))
    if pinned is not None: attest(pinned); return pinned
    require(initialize_existing or environment(repository) is None, 'DB_STORAGE_INITIALIZATION_REQUIRED')
    value = dict(schemaVersion=1, repository=str(repository), **selected,
                 runtime=observe(selected['runtimeRoot']), backup=observe(selected['backupRoot']), namespaceInodes={}, directoryInodes={}, authentikInitialized=False)
    for kind in ('runtime', 'backup'):
        try: fd = absolute_directory(value[kind + 'Root'])
        except FileNotFoundError: value['namespaceInodes'][kind] = None
        else:
            try: value['namespaceInodes'][kind] = os.fstat(fd).st_ino
            finally: os.close(fd)
    value['directoryInodes'] = directory_inodes(value)
    require(environment(repository) is not None or not (DATA_KEYS & set(value['directoryInodes'])), 'DB_STORAGE_EXISTING_ENVIRONMENT_REQUIRED')
    attest(value)
    return value


def publish(value, configuration=CONFIGURATION):
    require(os.geteuid() == 0, 'DB_STORAGE_ROOT_REQUIRED')
    raw = json.dumps(value, separators=(',', ':')).encode()
    require(0 < len(raw) <= 8192, 'DB_STORAGE_METADATA_LIMIT')
    parent = configuration.parent
    try: parent.mkdir(mode=0o755); os.chmod(parent, 0o755)
    except FileExistsError: pass
    require(str(parent.resolve(strict=True)) == str(parent), 'DB_STORAGE_ALIAS')
    info = parent.stat(follow_symlinks=False)
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == CONFIG_OWNER and not info.st_mode & 0o022, 'DB_STORAGE_METADATA_UNSAFE')
    directory = os.open(parent, DIR | os.O_NOFOLLOW)
    temporary = '.storage-' + uuid.uuid4().hex
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw); stream.flush(); os.fchmod(stream.fileno(), 0o644); os.fsync(stream.fileno())
        try: os.link(temporary, configuration.name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
        except FileExistsError: require(profile(configuration) == value, 'DB_STORAGE_CONFIGURATION_CHANGED')
        os.unlink(temporary, dir_fd=directory); os.fsync(directory)
    finally:
        with contextlib.suppress(FileNotFoundError): os.unlink(temporary, dir_fd=directory)
        os.close(directory)


def ensure_directory(parent, name, mode):
    created = False
    try: os.mkdir(name, mode, dir_fd=parent); created = True
    except FileExistsError: pass
    child = open_directory(parent, name)
    try:
        if created:
            os.fchmod(child, mode); os.fsync(child); os.fsync(parent)
        return child
    except BaseException:
        os.close(child); raise


def prepare(value):
    require(os.geteuid() == 0, 'DB_STORAGE_ROOT_REQUIRED'); attest(value)
    if is_ready(value): return value
    pins = {}
    for kind in ('runtime', 'backup'):
        mount = value[kind]['mountPoint']; fd = absolute_directory(mount)
        try:
            relative = os.path.relpath(value[kind + 'Root'], mount)
            if relative != '.':
                for component in relative.split('/'):
                    require(component not in ('', '.', '..'))
                    child = ensure_directory(fd, component, 0o755); os.close(fd); fd = child
            pins[kind] = os.fstat(fd).st_ino
            expected = value['namespaceInodes'][kind]
            require(expected is None or expected == pins[kind], 'DB_STORAGE_NAMESPACE_CHANGED')
            for name in ('sqlServer', 'postgres', 'mariaDb', 'mongoDb', 'valkey', 'valkey72'):
                child = ensure_directory(fd, name, 0o755)
                try:
                    for leaf in (('data', 'logs') if kind == 'runtime' else ('backup',)):
                        target = ensure_directory(child, leaf, 0o755 if kind == 'runtime' else 0o700)
                        try:
                            if name == 'sqlServer': os.fchown(target, 10001, 0); os.fchmod(target, 0o770)
                        finally: os.close(target)
                finally: os.close(child)
            if kind == 'backup':
                child = ensure_directory(fd, 'authentik', 0o755); os.close(child)
            os.fsync(fd)
        finally: os.close(fd)
    ready = dict(value, namespaceInodes=pins)
    ready['directoryInodes'] = directory_inodes(ready)
    attest(ready, prepared=True)
    return ready
def complete_preparation(previous, ready, configuration=CONFIGURATION):
    require(is_ready(ready), 'DB_STORAGE_PREPARATION_REQUIRED')
    mutable = {'namespaceInodes', 'directoryInodes'}
    require({k: v for k, v in ready.items() if k not in mutable} ==
            {k: v for k, v in previous.items() if k not in mutable})
    require(all(previous['namespaceInodes'][k] in (None, ready['namespaceInodes'][k]) for k in ('runtime', 'backup')))
    require(all(ready['directoryInodes'].get(k) == v for k, v in previous['directoryInodes'].items()))
    replace_profile(previous, ready, configuration)


def mark_authentik(value, configuration=CONFIGURATION):
    authentik_root(Path(value['repository']), value, initialized=True)
    require(is_ready(value), 'DB_STORAGE_PREPARATION_REQUIRED')
    if value['authentikInitialized']: return
    replace_profile(value, dict(value, authentikInitialized=True), configuration)


def replace_profile(previous, ready, configuration=CONFIGURATION):
    require(os.geteuid() == 0, 'DB_STORAGE_ROOT_REQUIRED')
    directory = os.open(configuration.parent, DIR | os.O_NOFOLLOW)
    temporary = '.storage-ready-' + uuid.uuid4().hex
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        current = profile(configuration)
        if current == ready: return
        require(current == previous, 'DB_STORAGE_CONFIGURATION_CHANGED')
        attest(ready, prepared=True)
        raw = json.dumps(ready, separators=(',', ':')).encode(); require(len(raw) <= 8192)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw); stream.flush(); os.fchmod(stream.fileno(), 0o644); os.fsync(stream.fileno())
        os.replace(temporary, configuration.name, src_dir_fd=directory, dst_dir_fd=directory); os.fsync(directory)
    finally:
        with contextlib.suppress(FileNotFoundError): os.unlink(temporary, dir_fd=directory)
        os.close(directory)



def check_containers(value, containers, *, review=None, reviewed=None):
    require(not (review and reviewed), 'DB_STORAGE_REVIEW_INVALID')
    parents = []
    require(isinstance(containers, list) and len(containers) <= 2048, 'DB_STORAGE_CONTAINER_METADATA_INVALID')
    owned = {('/database-platform-' + name): ('database-platform-' + project) for name, project in
             [('postgres', 'postgres'), ('mariadb', 'mariadb'), ('mongodb', 'mongodb'), ('sqlserver', 'sqlserver'),
              ('valkey', 'valkey'), ('valkey72', 'valkey-7-2'), ('authentik-server', 'authentik'), ('authentik-worker', 'authentik')]}
    for container in containers:
        require(isinstance(container, dict), 'DB_STORAGE_CONTAINER_METADATA_INVALID')
        name = container.get('Name'); require(isinstance(name, str) and len(name) <= 256, 'DB_STORAGE_CONTAINER_METADATA_INVALID')
        config = container.get('Config', {})
        require(isinstance(config, dict), 'DB_STORAGE_CONTAINER_METADATA_INVALID')
        labels = config.get('Labels') or {}
        require(isinstance(labels, dict), 'DB_STORAGE_CONTAINER_METADATA_INVALID')
        if name in owned and labels.get('com.docker.compose.project') == owned[name]: continue
        mounts = container.get('Mounts')
        require(isinstance(mounts, list) and len(mounts) <= 256, 'DB_STORAGE_CONTAINER_METADATA_INVALID')
        for mount in mounts:
            require(isinstance(mount, dict), 'DB_STORAGE_CONTAINER_METADATA_INVALID')
            source = mount.get('Source', '')
            require(isinstance(source, str) and len(source.encode()) <= 4096, 'DB_STORAGE_CONTAINER_METADATA_INVALID')
            if not source.startswith('/'): continue
            require(str(PurePosixPath(source)) == source and '..' not in PurePosixPath(source).parts
                    and not source.startswith('//'), 'DB_STORAGE_CONTAINER_METADATA_INVALID')
            for key in DEFAULTS:
                root = value[key]
                # Direct use is never reviewable, even if the same container
                # also has a broader mount or the mount is read-only.
                require(source != root and not source.startswith(root + '/'), 'DB_STORAGE_FOREIGN_CONTAINER')
                if source == '/' or root.startswith(source + '/'):
                    require(review is not None or reviewed is not None, 'DB_STORAGE_FOREIGN_CONTAINER')
                    require(re.fullmatch(r'/[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}', name) and
                            re.fullmatch('[a-f0-9]{64}', container.get('Id', '')) and
                            re.fullmatch('sha256:[a-f0-9]{64}', container.get('Image', '')) and
                            re.fullmatch(r'[0-9TZ:.+-]{10,48}', container.get('StartedAt', '')) and
                            mount.get('Type') == 'bind' and type(mount.get('RW')) is bool and
                            isinstance(mount.get('Destination'), str) and mount['Destination'].startswith('/') and
                            isinstance(mount.get('Propagation'), str), 'DB_STORAGE_REVIEW_INVALID')
                    if not parents or parents[-1] is not container:
                        parents.append(container)
    if not parents:
        require(reviewed is None, 'DB_STORAGE_REVIEW_CHANGED')
        return None
    parents.sort(key=lambda row: row['Id'])
    require(len({row['Id'] for row in parents}) == len(parents), 'DB_STORAGE_REVIEW_INVALID')
    # Bind the confirmation to both database roots and all projected mounts,
    # including the immutable image ID, container ID and start timestamp.
    payload = [{key: value[key] for key in DEFAULTS}, parents]
    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    if review is not None:
        for row in parents:
            require(review(row) is True, 'DB_STORAGE_REVIEW_DECLINED')
    else:
        require(reviewed == fingerprint, 'DB_STORAGE_REVIEW_CHANGED')
    return fingerprint


def checked_profile():
    value = profile(); require(value is not None, 'DB_STORAGE_CONFIGURATION_MISSING')
    selection(Path(value['repository'])); attest(value, prepared=True)
    return value


def io_settings(value):
    holder = os.environ.get('DB_STORAGE_HOLDER', '')
    require(re.fullmatch(r'[1-9][0-9]{0,9}', holder), 'DB_STORAGE_IO_CONTEXT_REQUIRED')
    result = {}
    for kind in ('runtime', 'backup'):
        text = os.environ.get('DB_STORAGE_' + kind.upper() + '_FD', '')
        require(re.fullmatch(r'[0-9]{1,4}', text) and 3 <= int(text) <= 4096, 'DB_STORAGE_IO_CONTEXT_REQUIRED')
        inherited = os.fstat(int(text)); actual = absolute_directory(value[kind + 'Root'])
        try:
            current = os.fstat(actual)
            require(stat.S_ISDIR(inherited.st_mode) and (inherited.st_dev, inherited.st_ino) ==
                    (current.st_dev, current.st_ino), 'DB_STORAGE_IO_CONTEXT_CHANGED')
            location = '/proc/' + holder + '/fd/' + text
            held = os.stat(location)
            require((held.st_dev, held.st_ino) == (current.st_dev, current.st_ino), 'DB_STORAGE_IO_CONTEXT_CHANGED')
            result['DB_STORAGE_' + kind.upper() + '_IO_ROOT'] = location
        finally: os.close(actual)
    return result


def run_guarded(engine, action, arguments):
    engines = ('postgres', 'mariaDb', 'mongoDb', 'sqlServer', 'valkey', 'valkey72', 'authentik')
    require(engine in engines and action in ('start', 'backup', 'restore', 'verify-backup', 'metadata'))
    require(len(arguments) <= 16 and all(len(a.encode()) <= 4096 for a in arguments))
    require(action != 'metadata' or engine != 'authentik')
    value = checked_profile(); repository = Path(value['repository'])
    script = repository / (('scripts/backup-metadata.sh') if action == 'metadata' else engine + '/scripts/' + action + '.sh')
    require(script.is_file() and not script.is_symlink() and str(script.resolve()) == str(script), 'DB_STORAGE_SCRIPT_UNSAFE')
    descriptors = []
    try:
        env = dict(os.environ); env['DB_STORAGE_HOLDER'] = str(os.getpid())
        for kind in ('runtime', 'backup'):
            fd = absolute_directory(value[kind + 'Root']); descriptors.append(fd)
            os.set_inheritable(fd, True); env['DB_STORAGE_' + kind.upper() + '_FD'] = str(fd)
        attest(value)
        os.execve('/bin/bash', ['bash', str(script), *arguments], env)
    finally:
        for fd in descriptors: os.close(fd)


def stop_stack(engine):
    projects = dict(postgres=('postgres', ['postgres']), mariaDb=('mariadb', ['mariadb']),
                    mongoDb=('mongodb', ['mongodb']), sqlServer=('sqlserver', ['sqlserver']),
                    valkey=('valkey', ['valkey']), valkey72=('valkey-7-2', ['valkey72']),
                    authentik=('authentik', ['authentik-server', 'authentik-worker']))
    require(engine in projects)
    project, names = projects[engine]; identifiers = []
    base = ['/usr/bin/docker', '--host', 'unix:///var/run/docker.sock']
    env = {'PATH': '/usr/bin:/bin', 'HOME': '/nonexistent', 'LANG': 'C'}
    for name in names:
        result = subprocess.run([*base, 'container', 'ls', '--all', '--no-trunc', '--filter',
                                 'name=^/database-platform-' + name + '$', '--filter',
                                 'label=com.docker.compose.project=database-platform-' + project,
                                 '--format', '{{.ID}}'], capture_output=True, timeout=10, env=env, cwd='/')
        require(result.returncode == 0 and len(result.stdout) <= 256, 'DB_STORAGE_STOP_UNAVAILABLE')
        rows = result.stdout.decode('ascii').splitlines()
        require(len(rows) <= 1 and all(re.fullmatch(r'[a-f0-9]{64}', row) for row in rows), 'DB_STORAGE_STOP_UNAVAILABLE')
        identifiers.extend(rows)
    if identifiers:
        stopped = subprocess.run([*base, 'container', 'stop', '--time', '10', *identifiers], capture_output=True,
                                 timeout=30, env=env, cwd='/')
        require(stopped.returncode == 0, 'DB_STORAGE_STOP_UNAVAILABLE')


def generation_lock_check():
    holder = os.environ.get('DB_ENV_GENERATION_HOLDER', '')
    text = os.environ.get('DB_ENV_GENERATION_FD', '')
    require(holder == str(os.getppid()) and re.fullmatch(r'[0-9]{1,4}', text) and 3 <= int(text) <= 4096,
            'DB_STORAGE_GENERATION_CONTEXT_REQUIRED')
    held = os.fstat(int(text)); actual = absolute_directory(str(REPOSITORY))
    try:
        expected = os.fstat(actual)
        require(stat.S_ISDIR(held.st_mode) and (held.st_dev, held.st_ino) == (expected.st_dev, expected.st_ino),
                'DB_STORAGE_GENERATION_CONTEXT_CHANGED')
        fcntl.flock(int(text), fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally: os.close(actual)


def generate_guarded(arguments):
    require(len(arguments) <= 16 and all(len(a.encode()) <= 4096 for a in arguments))
    directory = absolute_directory(str(REPOSITORY))
    try:
        deadline = time.monotonic() + 30
        while True:
            try: fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB); break
            except BlockingIOError:
                require(time.monotonic() < deadline, 'DB_STORAGE_GENERATION_BUSY'); time.sleep(0.05)
        os.set_inheritable(directory, True)
        env = dict(os.environ, DB_ENV_GENERATION_HOLDER=str(os.getpid()), DB_ENV_GENERATION_FD=str(directory))
        os.execve('/bin/bash', ['bash', str(REPOSITORY / 'bootstrap/generate-env.sh'), *arguments], env)
    finally: os.close(directory)


def main():
    if sys.argv[1:2] == ['generate']:
        generate_guarded(sys.argv[2:]); return
    if sys.argv[1:] == ['generation-lock-check']:
        generation_lock_check(); return
    if sys.argv[1:2] == ['stop']:
        require(len(sys.argv) == 3); stop_stack(sys.argv[2]); return
    if sys.argv[1:2] == ['run']:
        require(len(sys.argv) >= 4)
        run_guarded(sys.argv[2], sys.argv[3], sys.argv[4:]); return
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('operation', choices=('settings', 'validate', 'plan', 'configure', 'check', 'prepare', 'mark-authentik', 'authentik-root', 'container-check', 'fd-settings'))
    p.add_argument('--runtime-root'); p.add_argument('--backup-root'); p.add_argument('--storage-mode', choices=MODES)
    p.add_argument('--initialize-existing', action='store_true', help='Explicitly initialize a missing storage registration for an existing private environment; never changes an existing pin')
    p.add_argument('--reviewed-parent-set')
    args = p.parse_args()
    require(args.reviewed_parent_set is None or (args.operation == 'container-check' and
            re.fullmatch('[a-f0-9]{64}', args.reviewed_parent_set)), 'DB_STORAGE_REVIEW_INVALID')
    explicit = any((args.runtime_root, args.backup_root, args.storage_mode))
    require(not args.initialize_existing or args.operation in ('plan', 'configure'))
    if args.operation == 'fd-settings':
        require(not explicit)
        for key, value in io_settings(checked_profile()).items(): print(key + '\t' + value)
        return
    if args.operation == 'container-check':
        value, _ = selection(REPOSITORY, args.runtime_root, args.backup_root, args.storage_mode)
        raw = sys.stdin.buffer.read(1024 * 1024 + 1); require(len(raw) <= 1024 * 1024, 'DB_STORAGE_CONTAINER_METADATA_LIMIT')
        check_containers(value, json.loads(raw, object_pairs_hook=unique), reviewed=args.reviewed_parent_set); return
    if args.operation == 'validate':
        require(args.runtime_root and args.backup_root)
        roots(dict(runtimeRoot=args.runtime_root, backupRoot=args.backup_root), REPOSITORY)
        return
    if args.operation in ('check', 'prepare', 'mark-authentik'):
        require(not explicit)
        if args.operation in ('prepare', 'mark-authentik'): require(os.geteuid() == 0, 'DB_STORAGE_ROOT_REQUIRED')
        value = profile(); require(value is not None, 'DB_STORAGE_CONFIGURATION_MISSING')
        selection(Path(value['repository']))
        if args.operation == 'prepare': require(environment(Path(value['repository'])) is not None, 'DB_STORAGE_ENVIRONMENT_REQUIRED')
        attest(value, prepared=args.operation != 'prepare')
        if args.operation == 'prepare': complete_preparation(value, prepare(value))
        if args.operation == 'mark-authentik': mark_authentik(value)
        return
    if args.operation == 'authentik-root':
        value, pinned = selection(REPOSITORY, args.runtime_root, args.backup_root, args.storage_mode)
        print(authentik_root(REPOSITORY, value, initialized=bool(pinned and pinned['authentikInitialized'])))
        return
    if args.operation == 'settings':
        value, _ = selection(REPOSITORY, args.runtime_root, args.backup_root, args.storage_mode)
    else:
        if args.operation in ('plan', 'configure'): require(os.geteuid() == 0, 'DB_STORAGE_ROOT_REQUIRED')
        value = plan(REPOSITORY, args.runtime_root, args.backup_root, args.storage_mode, initialize_existing=args.initialize_existing)
        if args.operation == 'configure': publish(value)
    for key, field in [('NVME_DATA_ROOT', 'runtimeRoot'), ('HDD_DATA_ROOT', 'backupRoot'), ('DATABASE_PLATFORM_STORAGE_MODE', 'mode')]:
        print(key + '\t' + value[field])


if __name__ == '__main__':
    try: main()
    except (ValueError, OSError, TypeError, KeyError, subprocess.SubprocessError, RecursionError):
        print('DB_STORAGE_REJECTED', file=sys.stderr); raise SystemExit(2) from None
