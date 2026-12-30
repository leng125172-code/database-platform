"""Private fixture files and real Bash/FD boundaries; mount discovery is mocked here."""
import copy
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('db_storage_layout', ROOT / 'bootstrap/storage-layout.py')
M = importlib.util.module_from_spec(SPEC); SPEC.loader.exec_module(M)
FACT = {'mountPoint': '/', 'filesystemUuid': '11111111-1111-1111-1111-111111111111'}


class StorageLayoutTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(prefix='db-storage-'); self.addCleanup(t.cleanup)
        self.root = Path(t.name); self.repo = self.root / 'repository'; self.repo.mkdir()
        self.config = self.root / 'policy/storage-layout.json'; self.config.parent.mkdir(mode=0o700)
        owner = patch.object(M, 'CONFIG_OWNER', os.geteuid()); owner.start(); self.addCleanup(owner.stop)
        self.value = dict(schemaVersion=1, repository=str(self.repo), runtimeRoot='/srv/db/runtime',
                          backupRoot='/srv/db/archive', mode='local-retention', runtime=dict(FACT), backup=dict(FACT), namespaceInodes=dict(runtime=None, backup=None), directoryInodes={}, authentikInitialized=False)

    def write_profile(self, value=None):
        self.config.write_text(json.dumps(value or self.value)); self.config.chmod(0o644)

    def env(self, runtime='/srv/db/runtime', backup='/srv/db/archive'):
        p = self.repo / '.env'
        p.write_text(f'NVME_DATA_ROOT={runtime}\nHDD_DATA_ROOT={backup}\nSECRET=$(touch /not-executed)\n')
        p.chmod(0o600); return p

    def test_private_environment_is_data_and_does_not_evaluate_other_fields(self):
        p = self.env(); before = (p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns)
        self.assertEqual(dict(NVME_DATA_ROOT='/srv/db/runtime', HDD_DATA_ROOT='/srv/db/archive'), M.environment(self.repo))
        self.assertEqual(before, (p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns))

    def test_readonly_plan_accepts_a_future_checkout_but_never_a_lost_registered_repository(self):
        self.repo.rmdir()
        with patch.object(M, 'observe', return_value=FACT), patch.object(M, 'persistent_mount'):
            self.assertEqual(self.value, M.plan(self.repo, '/srv/db/runtime', '/srv/db/archive',
                                               'local-retention', configuration=self.config))
        self.assertFalse(self.repo.exists()); self.assertFalse(self.config.exists())
        with self.assertRaises(FileNotFoundError): M.selection(self.repo, configuration=self.config)
        self.write_profile(); before = self.config.read_bytes()
        with self.assertRaises(FileNotFoundError): M.plan(self.repo, configuration=self.config)
        self.assertEqual(before, self.config.read_bytes())
        self.config.unlink()
        alias = self.root / 'alias'; alias.symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(M.Rejected, 'ALIAS'):
            M.plan(alias / 'future', '/srv/db/runtime', '/srv/db/archive', 'local-retention', configuration=self.config)

    def test_environment_duplicates_shell_paths_links_size_and_permissions_reject(self):
        p = self.env()
        for content in ['NVME_DATA_ROOT=/srv/db/a\nNVME_DATA_ROOT=/srv/db/b\nHDD_DATA_ROOT=/srv/db/c\n',
                        'NVME_DATA_ROOT=$(id)\nHDD_DATA_ROOT=/srv/db/c\n', 'x' * 65537]:
            p.write_text(content)
            with self.assertRaises(M.Rejected): M.environment(self.repo)
        self.env(); p.chmod(0o644)
        with self.assertRaises(M.Rejected): M.environment(self.repo)
        p.unlink(); p.symlink_to(self.repo / 'absent')
        with self.assertRaises(OSError): M.environment(self.repo)

    def test_root_selection_rejects_overlap_alias_system_source_empty_and_dot_paths(self):
        for runtime, backup in [('/', '/srv/archive'), ('/etc/db/data', '/srv/archive'),
                                ('/srv/db', '/srv/db/archive'), ('/srv/db/runtime', '/srv/db/runtime'),
                                (str(self.repo / 'runtime'), '/srv/archive'), ('/srv/db/../runtime', '/srv/archive'),
                                ('', '/srv/archive'), ('/srv/my data/runtime', '/srv/archive')]:
            with self.subTest(runtime=runtime), self.assertRaises(M.Rejected):
                M.selection(self.repo, runtime, backup, configuration=self.config)
        alias = self.root / 'alias'; alias.symlink_to(self.repo, target_is_directory=True)
        with self.assertRaisesRegex(M.Rejected, 'ALIAS'): M.selection(alias, configuration=self.config)

    def test_existing_private_settings_and_pinned_policy_cannot_silently_retarget(self):
        p = self.env(); self.write_profile(); before = p.read_bytes()
        selected, pinned = M.selection(self.repo, configuration=self.config)
        self.assertEqual(selected['runtimeRoot'], self.value['runtimeRoot']); self.assertEqual(pinned, self.value)
        for args in [dict(runtime='/srv/other/runtime'), dict(mode='separate-filesystems')]:
            with self.assertRaises(M.Rejected): M.selection(self.repo, configuration=self.config, **args)
        self.assertEqual(before, p.read_bytes())

    def test_missing_pin_for_existing_environment_requires_explicit_initialization(self):
        self.env()
        with patch.object(M, 'observe', return_value=FACT), patch.object(M, 'persistent_mount'):
            with self.assertRaisesRegex(M.Rejected, 'INITIALIZATION_REQUIRED'):
                M.plan(self.repo, mode='local-retention', configuration=self.config)
            value = M.plan(self.repo, mode='local-retention', configuration=self.config, initialize_existing=True)
        self.assertEqual(value, self.value); self.assertFalse(self.config.exists())

    def test_authentik_conflict_refuses_plan_and_generation_before_discovery_or_credentials(self):
        app = self.repo / 'authentik'; app.mkdir()
        private = app / '.env'
        marker = self.root / 'must-not-execute'
        private.write_text('AUTHENTIK_DATA_ROOT=/srv/foreign/authentik\nSECRET=$(touch ' + str(marker) + ')\n')
        private.chmod(0o600)
        before = (private.read_bytes(), private.stat().st_ino, private.stat().st_mtime_ns)
        with patch.object(M, 'observe') as discover, patch.object(M, 'persistent_mount') as mounts:
            for pinned in [False, True]:
                if pinned: self.write_profile()
                with self.assertRaisesRegex(M.Rejected, 'AUTHENTIK_CONFLICT'):
                    M.plan(self.repo, '/srv/db/runtime', '/srv/db/archive', 'local-retention', configuration=self.config)
            discover.assert_not_called(); mounts.assert_not_called()
        self.config.unlink()
        (self.repo / 'bootstrap').mkdir()
        for name in ['generate-env.sh', 'storage-layout.py', 'resource-profile.py', 'resource-tuning.py']:
            text = (ROOT / 'bootstrap' / name).read_text().replace('/etc/database-platform/storage-layout.json', str(self.config))
            (self.repo / 'bootstrap' / name).write_text(text)
        for name in ['.env.example', '.images.env.example']: shutil.copy2(ROOT / name, self.repo / name)
        result = subprocess.run(['bash', str(self.repo / 'bootstrap/generate-env.sh'),
                                 '--runtime-root', '/srv/db/runtime', '--backup-root', '/srv/db/archive'],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(2, result.returncode)
        self.assertFalse((self.repo / '.env').exists()); self.assertFalse((self.repo / '.images.env').exists())
        self.assertFalse(self.config.exists()); self.assertFalse(marker.exists())
        self.assertEqual(before, (private.read_bytes(), private.stat().st_ino, private.stat().st_mtime_ns))
        self.assertNotIn('SECRET=', result.stdout + result.stderr)
        private.write_text('AUTHENTIK_DATA_ROOT=/srv/db/archive/authentik\n')
        with patch.object(M, 'observe', return_value=FACT), patch.object(M, 'persistent_mount'):
            self.assertEqual(self.value, M.plan(self.repo, '/srv/db/runtime', '/srv/db/archive', 'local-retention', configuration=self.config))
        private.unlink(); app.rmdir()
        foreign = self.root / 'foreign-auth'; foreign.mkdir()
        app.symlink_to(foreign, target_is_directory=True)
        with self.assertRaisesRegex(M.Rejected, 'ALIAS'):
            M.plan(self.repo, '/srv/db/runtime', '/srv/db/archive', 'local-retention', configuration=self.config)

    def test_same_filesystem_is_local_retention_only_and_never_creates_namespace(self):
        with patch.object(M, 'observe', return_value=FACT), patch.object(M, 'persistent_mount'):
            with self.assertRaisesRegex(M.Rejected, 'SEPARATE_FILESYSTEMS_REQUIRED'):
                M.plan(self.repo, '/srv/db/runtime', '/srv/db/archive', configuration=self.config)
            value = M.plan(self.repo, '/srv/db/runtime', '/srv/db/archive', 'local-retention', configuration=self.config)
        self.assertEqual(value, self.value); self.assertFalse(self.config.exists()); self.assertEqual(list(self.repo.iterdir()), [])

    def test_profile_strict_schema_duplicate_keys_bounds_and_unsafe_metadata(self):
        bad = [dict(self.value, schemaVersion=True), dict(self.value, extra=1), dict(self.value, mode='independent-backup'),
               dict(self.value, backupRoot=self.value['runtimeRoot']), dict(self.value, runtime=dict(FACT, extra=1)),
               dict(self.value, authentikInitialized=True), dict(self.value, authentikInitialized=1),
               dict(self.value, directoryInodes={'foreign/data': 5}),
               dict(self.value, directoryInodes={'runtime/postgres/data': True})]
        for value in bad:
            self.write_profile(value)
            with self.assertRaises(M.Rejected): M.profile(self.config)
        self.config.write_text('{"schemaVersion":1,"schemaVersion":1}'); self.config.chmod(0o644)
        with self.assertRaises(M.Rejected): M.profile(self.config)
        self.write_profile(); self.config.chmod(0o666)
        with self.assertRaises(M.Rejected): M.profile(self.config)
        self.write_profile(); os.link(self.config, self.root / 'hardlink')
        with self.assertRaises(M.Rejected): M.profile(self.config)

    def test_mount_identity_change_refuses_without_configuration_or_environment_writes(self):
        self.write_profile(); p = self.env(); before = (self.config.read_bytes(), p.read_bytes())
        changed = dict(FACT, filesystemUuid='22222222-2222-2222-2222-222222222222')
        with patch.object(M, 'observe', side_effect=[FACT, changed]), patch.object(M, 'persistent_mount'):
            with self.assertRaisesRegex(M.Rejected, 'DEVICE_CHANGED'): M.plan(self.repo, configuration=self.config)
        self.assertEqual(before, (self.config.read_bytes(), p.read_bytes()))

    def test_atomic_profile_publication_replay_and_conflict_preserve_original_inode(self):
        with patch.object(M.os, 'geteuid', return_value=0):
            M.publish(self.value, self.config)
            before = (self.config.read_bytes(), self.config.stat().st_ino, self.config.stat().st_mtime_ns)
            M.publish(self.value, self.config)
            with self.assertRaisesRegex(M.Rejected, 'CONFIGURATION_CHANGED'):
                M.publish(dict(self.value, runtimeRoot='/srv/changed/runtime'), self.config)
        self.assertEqual(before, (self.config.read_bytes(), self.config.stat().st_ino, self.config.stat().st_mtime_ns))
        self.assertEqual(0o644, stat.S_IMODE(self.config.stat().st_mode))
        self.assertEqual([self.config], list(self.config.parent.iterdir()))

    def test_foreign_container_ancestor_descendant_equal_or_root_mount_is_refused(self):
        for source in ['/srv/db', '/srv/db/runtime', '/srv/db/runtime/data', '/srv/db/archive/backup', '/']:
            with self.subTest(source=source), self.assertRaisesRegex(M.Rejected, 'FOREIGN_CONTAINER'):
                M.check_containers(self.value, [dict(Name='/foreign', Config={}, Mounts=[dict(Source=source)])])
        M.check_containers(self.value, [dict(Name='/foreign', Config={}, Mounts=[dict(Source='/srv/db/runtime-other')])])
        M.check_containers(self.value, [])

    def parent(self, source='/'):
        return dict(Name='/monitor', Id='a'*64, Image='sha256:'+'b'*64, StartedAt='2026-12-30T01:00:00Z',
                    Mounts=[dict(Source=source, Type='bind', Destination='/host', Propagation='rslave', RW=True)])

    def test_parent_confirmation_only_for_identical_running_container_and_roots(self):
        row = self.parent()
        calls = []
        proof = M.check_containers(self.value, [row], review=lambda c: calls.append(c['Name']) or True)
        self.assertEqual(calls, ['/monitor'])
        self.assertEqual(proof, M.check_containers(self.value, [row], reviewed=proof))
        for change in [dict(Id='d'*64), dict(Image='sha256:'+'e'*64), dict(Name='/other'),
                       dict(StartedAt='2026-12-30T01:05:00Z')]:
            with self.assertRaisesRegex(M.Rejected, 'REVIEW_CHANGED'):
                M.check_containers(self.value, [dict(row, **change)], reviewed=proof)
        for change in [dict(Source='/srv'), dict(RW=False), dict(Destination='/tmp'), dict(Propagation='private')]:
            with self.assertRaisesRegex(M.Rejected, 'REVIEW_CHANGED'):
                M.check_containers(self.value, [dict(row, Mounts=[dict(row['Mounts'][0], **change)])], reviewed=proof)
        with self.assertRaisesRegex(M.Rejected, 'REVIEW_CHANGED'):
            M.check_containers(dict(self.value, backupRoot='/other/root'), [row], reviewed=proof)
        with self.assertRaisesRegex(M.Rejected, 'REVIEW_CHANGED'):
            M.check_containers(self.value, [], reviewed=proof)
        with self.assertRaisesRegex(M.Rejected, 'DECLINED'):
            M.check_containers(self.value, [row, dict(row, Id='c'*64)], review=lambda c: c == row)

    def test_direct_conflicts_never_prompt_and_cannot_be_confirmed(self):
        proof = M.check_containers(self.value, [self.parent()], review=lambda _: True)
        for source in ['/srv/db/runtime','/srv/db/archive','/srv/db/runtime/db','/srv/db/archive/backups']:
            row = self.parent()
            row['Mounts'].append(dict(Source=source, RW=False))
            for options in [dict(reviewed=proof), dict(review=lambda _: self.fail('unexpected prompt'))]:
                with self.assertRaisesRegex(M.Rejected, 'FOREIGN_CONTAINER'):
                    M.check_containers(self.value, [row], **options)

    def test_only_exact_owned_container_and_project_is_exempt_from_conflict(self):
        container = dict(Name='/database-platform-postgres', Config=dict(Labels={'com.docker.compose.project': 'database-platform-postgres'}),
                         Mounts=[dict(Source=self.value['runtimeRoot'] + '/postgres/data')])
        M.check_containers(self.value, [container])
        for changed in [dict(container, Name='/database-platform-foreign'), dict(container, Config={})]:
            with self.assertRaisesRegex(M.Rejected, 'FOREIGN_CONTAINER'): M.check_containers(self.value, [changed])
        for malformed in [{}, [dict(Name='/foreign', Mounts='bad')], [dict(Name='/foreign', Mounts=[dict(Source=2)])]]:
            with self.assertRaises((M.Rejected, TypeError)): M.check_containers(self.value, malformed)

    def test_io_capabilities_are_bound_to_both_expected_directory_inodes(self):
        runtime, backup, foreign = (self.root / name for name in ('runtime', 'backup', 'foreign'))
        for p in (runtime, backup, foreign): p.mkdir()
        fds = [os.open(p, os.O_RDONLY | os.O_DIRECTORY) for p in (runtime, backup, foreign)]
        value = dict(runtimeRoot=str(runtime), backupRoot=str(backup))
        try:
            env = dict(DB_STORAGE_HOLDER=str(os.getpid()), DB_STORAGE_RUNTIME_FD=str(fds[0]), DB_STORAGE_BACKUP_FD=str(fds[1]))
            with patch.dict(os.environ, env):
                result = M.io_settings(value)
                self.assertEqual(result['DB_STORAGE_BACKUP_IO_ROOT'], f'/proc/{os.getpid()}/fd/{fds[1]}')
                with patch.dict(os.environ, {'DB_STORAGE_BACKUP_FD': str(fds[2])}):
                    with self.assertRaisesRegex(M.Rejected, 'CONTEXT_CHANGED'): M.io_settings(value)
                with patch.dict(os.environ, {'DB_STORAGE_HOLDER': '../unapproved'}):
                    with self.assertRaisesRegex(M.Rejected, 'CONTEXT_REQUIRED'): M.io_settings(value)
        finally:
            for fd in fds: os.close(fd)

    def test_stop_uses_fixed_local_project_and_remains_available_without_storage(self):
        calls = []
        def invoke(argv, **kwargs):
            calls.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, 0, b'a' * 64 + b'\n' if 'ls' in argv else b'', b'')
        with patch.object(M, 'profile', side_effect=AssertionError('stop must not require storage')), patch.object(M.subprocess, 'run', side_effect=invoke):
            M.stop_stack('postgres')
        self.assertEqual(len(calls), 2)
        self.assertIn('name=^/database-platform-postgres$', calls[0][0])
        self.assertIn('label=com.docker.compose.project=database-platform-postgres', calls[0][0])
        self.assertEqual(calls[1][0][-1], 'a' * 64)
        self.assertEqual(calls[0][0][1:3], ['--host', 'unix:///var/run/docker.sock'])
        self.assertNotIn('DOCKER_HOST', calls[0][1]['env'])
        with patch.object(M.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, b'', b'private')):
            with self.assertRaisesRegex(M.Rejected, 'STOP_UNAVAILABLE'): M.stop_stack('postgres')

    def test_directory_identity_observation_does_not_require_data_read_access(self):
        value = copy.deepcopy(self.value)
        for kind, names in M.DIRECTORIES.items():
            root = self.root / kind; root.mkdir()
            value[kind + 'Root'] = str(root)
            value[kind] = dict(FACT, mountPoint=str(self.root))
            value['namespaceInodes'][kind] = root.stat().st_ino
            for name in names: (root / name).mkdir(parents=True, exist_ok=True)
        value['directoryInodes'] = M.directory_inodes(value)
        private = Path(value['runtimeRoot']) / 'postgres/data'; private.chmod(0)
        try:
            if os.getuid() != 0:
                with self.assertRaises(PermissionError): list(private.iterdir())
            with patch.object(M, 'attest_namespace'), patch.object(M, 'persistent_mount'):
                M.attest(value, prepared=True)
            self.assertEqual(value['directoryInodes'], M.directory_inodes(value))
        finally: private.chmod(0o700)

    def test_prepared_directory_loss_or_replacement_never_recreates_or_adopts(self):
        value = copy.deepcopy(self.value)
        for kind, names in M.DIRECTORIES.items():
            root = self.root / kind; root.mkdir()
            value[kind + 'Root'] = str(root)
            value[kind] = dict(FACT, mountPoint=str(self.root))
            value['namespaceInodes'][kind] = root.stat().st_ino
            for name in names: (root / name).mkdir(parents=True, exist_ok=True)
        value['directoryInodes'] = M.directory_inodes(value)
        self.assertEqual(M.DIRECTORY_KEYS, set(value['directoryInodes']))
        with patch.object(M, 'attest_namespace'), \
             patch.object(M, 'persistent_mount'), patch.object(M.os, 'geteuid', return_value=0):
            self.assertEqual(value, M.prepare(value))
            for key in ['runtime/postgres/data', 'backup/valkey/backup']:
                kind, name = key.split('/', 1); target = Path(value[kind + 'Root']) / name
                sentinel = target / 'sentinel'; sentinel.write_bytes(b'original private data')
                before = (sentinel.read_bytes(), sentinel.stat().st_ino, sentinel.stat().st_uid, sentinel.stat().st_mode)
                held = target.with_name(target.name + '.held'); target.rename(held)
                with self.assertRaisesRegex(M.Rejected, 'DIRECTORY_CHANGED'): M.prepare(value)
                self.assertFalse(target.exists())
                target.mkdir()
                with self.assertRaisesRegex(M.Rejected, 'DIRECTORY_CHANGED'): M.prepare(value)
                self.assertEqual([], list(target.iterdir()))
                target.rmdir(); held.rename(target)
                self.assertEqual(before, (sentinel.read_bytes(), sentinel.stat().st_ino, sentinel.stat().st_uid, sentinel.stat().st_mode))
                self.assertEqual(value, M.prepare(value))

    def test_prepared_registration_never_regenerates_lost_private_pair(self):
        value = dict(self.value, namespaceInodes=dict(runtime=11, backup=12),
                     directoryInodes={k: i + 1 for i, k in enumerate(sorted(M.DIRECTORY_KEYS))})
        self.write_profile(value)
        before = (self.config.read_bytes(), self.config.stat().st_ino, self.config.stat().st_mtime_ns)
        with self.assertRaisesRegex(M.Rejected, 'ENVIRONMENT_MISSING'):
            M.selection(self.repo, configuration=self.config)
        (self.repo / 'bootstrap').mkdir()
        for name in ['generate-env.sh', 'storage-layout.py', 'resource-profile.py', 'resource-tuning.py']:
            text = (ROOT / 'bootstrap' / name).read_text().replace('/etc/database-platform/storage-layout.json', str(self.config))
            text = text.replace('CONFIG_OWNER = 0', 'CONFIG_OWNER = ' + str(os.geteuid()))
            (self.repo / 'bootstrap' / name).write_text(text)
        for name in ['.env.example', '.images.env.example']: shutil.copy2(ROOT / name, self.repo / name)
        result = subprocess.run(['bash', str(self.repo / 'bootstrap/generate-env.sh')], capture_output=True, text=True, timeout=10)
        self.assertEqual(2, result.returncode)
        self.assertFalse((self.repo / '.env').exists()); self.assertFalse((self.repo / '.images.env').exists())
        self.assertEqual(before, (self.config.read_bytes(), self.config.stat().st_ino, self.config.stat().st_mtime_ns))

    def test_initialized_identity_missing_private_file_refuses_before_discovery(self):
        value = dict(self.value, namespaceInodes=dict(runtime=11, backup=12),
                     directoryInodes={k: i + 1 for i, k in enumerate(sorted(M.DIRECTORY_KEYS))}, authentikInitialized=True)
        self.write_profile(value); self.env()
        with patch.object(M, 'observe') as discover:
            with self.assertRaisesRegex(M.Rejected, 'AUTHENTIK_ENVIRONMENT_MISSING'):
                M.plan(self.repo, configuration=self.config)
            discover.assert_not_called()
        self.assertFalse((self.repo / 'authentik/.env').exists())
        self.assertEqual(value, M.selection(self.repo, configuration=self.config)[1])
        archive = self.root / 'private-archive'; (archive / 'authentik/data').mkdir(parents=True)
        with self.assertRaisesRegex(M.Rejected, 'AUTHENTIK_ENVIRONMENT_MISSING'):
            M.authentik_root(self.repo, dict(self.value, backupRoot=str(archive)))

    def test_identity_initialized_marker_is_atomic_one_way_and_rerun_keeps_files(self):
        value = dict(self.value, namespaceInodes=dict(runtime=11, backup=12),
                     directoryInodes={k: i + 1 for i, k in enumerate(sorted(M.DIRECTORY_KEYS))})
        self.write_profile(value); self.env()
        app = self.repo / 'authentik'; app.mkdir()
        private = app / '.env'; private.write_text('AUTHENTIK_DATA_ROOT=/srv/db/archive/authentik\nSECRET=fixture-only\n'); private.chmod(0o600)
        with patch.object(M.os, 'geteuid', return_value=0), patch.object(M, 'attest'):
            M.mark_authentik(value, self.config)
            marked = M.profile(self.config); self.assertTrue(marked['authentikInitialized'])
            before = [(p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns) for p in [self.config, self.repo / '.env', private]]
            M.mark_authentik(marked, self.config)
            with self.assertRaisesRegex(M.Rejected, 'CONFIGURATION_CHANGED'):
                M.complete_preparation(value, value, self.config)
        self.assertEqual(before, [(p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns) for p in [self.config, self.repo / '.env', private]])

    def test_two_real_concurrent_generators_publish_only_one_credential_pair(self):
        (self.repo / 'bootstrap').mkdir()
        for name in ['generate-env.sh', 'storage-layout.py', 'resource-profile.py', 'resource-tuning.py']:
            text = (ROOT / 'bootstrap' / name).read_text().replace('/etc/database-platform/storage-layout.json', str(self.config))
            (self.repo / 'bootstrap' / name).write_text(text)
        for name in ['.env.example', '.images.env.example']: shutil.copy2(ROOT / name, self.repo / name)
        args = ['bash', str(self.repo / 'bootstrap/generate-env.sh'),
                '--runtime-root', '/srv/' + self.root.name + '/runtime',
                '--backup-root', '/srv/' + self.root.name + '/archive']
        processes = [subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(2)]
        try:
            results = [p.communicate(timeout=10) for p in processes]
            self.assertEqual([0, 1], sorted(p.returncode for p in processes))
            raw = (self.repo / '.env').read_bytes()
            self.assertEqual(stat.S_IMODE((self.repo / '.env').stat().st_mode), 0o600)
            self.assertNotIn(b'<generate-', raw)
            self.assertTrue((self.repo / '.images.env').is_file())
            self.assertEqual(sorted(p.name for p in self.repo.iterdir()), ['.env', '.env.example', '.images.env', '.images.env.example', 'bootstrap'])
            for out, err in results: self.assertNotIn(raw, out + err)
        finally:
            for p in processes:
                if p.poll() is None: p.kill()
                p.wait()

    def test_generation_from_custom_paths_changes_only_roots_and_preserves_existing_secret_file(self):
        (self.repo / 'bootstrap').mkdir()
        for name in ['generate-env.sh', 'storage-layout.py', 'resource-profile.py', 'resource-tuning.py']:
            text = (ROOT / 'bootstrap' / name).read_text().replace('/etc/database-platform/storage-layout.json', str(self.config))
            (self.repo / 'bootstrap' / name).write_text(text)
        for name in ['.env.example', '.images.env.example']: shutil.copy2(ROOT / name, self.repo / name)
        args = ['bash', str(self.repo / 'bootstrap/generate-env.sh'), '--runtime-root', '/srv/db/runtime', '--backup-root', '/srv/db/archive']
        result = subprocess.run(args, capture_output=True, text=True, timeout=10)
        self.assertEqual(0, result.returncode, result.stderr)
        raw = (self.repo / '.env').read_bytes(); self.assertIn(b'NVME_DATA_ROOT=/srv/db/runtime\n', raw)
        self.assertIn(b'HDD_DATA_ROOT=/srv/db/archive\n', raw); self.assertNotIn(b'<generate-', raw)
        self.assertEqual(0o600, stat.S_IMODE((self.repo / '.env').stat().st_mode))
        result = subprocess.run(args, capture_output=True, text=True, timeout=10)
        self.assertNotEqual(0, result.returncode); self.assertEqual(raw, (self.repo / '.env').read_bytes())
        self.assertNotIn(raw.decode(), result.stdout + result.stderr)


@unittest.skipUnless(os.geteuid() == 0, 'isolated Linux root required for actual ownership preparation')
class StoragePreparationTests(unittest.TestCase):
    def test_umask_new_ancestors_existing_permissions_data_and_unrelated_paths_are_preserved(self):
        with tempfile.TemporaryDirectory(prefix='db-prepare-') as t:
            root = Path(t); value = dict(runtimeRoot=str(root / 'runtime/a'), backupRoot=str(root / 'archive/a'),
                                       runtime=dict(FACT, mountPoint=t), backup=dict(FACT, mountPoint=t), namespaceInodes=dict(runtime=None, backup=None), directoryInodes={}, authentikInitialized=False)
            original = root / 'runtime'; original.mkdir(mode=0o750); original.chmod(0o750)
            sentinel = original / 'sentinel'; sentinel.write_bytes(b'original'); old = os.umask(0o077)
            try:
                with patch.object(M, 'attest'):
                    ready = M.prepare(value); M.prepare(ready)
            finally: os.umask(old)
            self.assertEqual(sentinel.read_bytes(), b'original'); self.assertEqual(stat.S_IMODE(original.stat().st_mode), 0o750)
            for key in ('runtimeRoot', 'backupRoot'):
                self.assertEqual(stat.S_IMODE(Path(value[key]).stat().st_mode), 0o755)
            postgres = Path(value['runtimeRoot']) / 'postgres/data'
            self.assertEqual(stat.S_IMODE(postgres.stat().st_mode), 0o755)
            sql = Path(value['runtimeRoot']) / 'sqlServer/data'
            self.assertEqual((sql.stat().st_uid, sql.stat().st_gid, stat.S_IMODE(sql.stat().st_mode)), (10001, 0, 0o770))
            self.assertEqual(stat.S_IMODE((Path(value['backupRoot']) / 'authentik').stat().st_mode), 0o755)

    def test_symlink_or_cross_mount_child_never_changes_foreign_contents(self):
        with tempfile.TemporaryDirectory(prefix='db-prepare-alias-') as t:
            root = Path(t); outside = root / 'foreign'; outside.mkdir(); sentinel = outside / 'data'; sentinel.write_bytes(b'private')
            (root / 'runtime').symlink_to(outside, target_is_directory=True)
            value = dict(runtimeRoot=str(root / 'runtime/a'), backupRoot=str(root / 'archive/a'),
                         runtime=dict(FACT, mountPoint=t), backup=dict(FACT, mountPoint=t), namespaceInodes=dict(runtime=None, backup=None), directoryInodes={}, authentikInitialized=False)
            with patch.object(M, 'attest'), self.assertRaises(OSError): M.prepare(value)
            self.assertEqual(sentinel.read_bytes(), b'private'); self.assertEqual(list(outside.iterdir()), [sentinel])


if __name__ == '__main__': unittest.main()
