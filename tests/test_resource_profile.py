"""Fresh templates, retained private settings and real generation boundaries."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('test_profile', ROOT / 'bootstrap/resource-profile.py')
M = importlib.util.module_from_spec(SPEC); SPEC.loader.exec_module(M)


class ResourceProfileTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='db-profile-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        for relative in ['.env.example', '.images.env.example', 'authentik/.env.example',
                         'mariaDb/config/50-server.cnf']:
            p = self.root / relative; p.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / relative, p)

    def private(self, profile=None, *, identity=False):
        p = self.root / ('authentik/.env' if identity else '.env')
        template = 'authentik/.env.example' if identity else '.env.example'
        text = (self.root / template).read_text()
        if profile is not None:
            text += M.MARKER + '=' + profile + '\n'
        p.write_text(text + 'SYNTHETIC_SECRET=do-not-output-this\n'); p.chmod(0o600)
        if not identity:
            p = self.root / '.images.env'; shutil.copy2(self.root / '.images.env.example', p)

    def test_legacy_is_default_and_render_preserves_every_original_assignment(self):
        result = M.plan(self.root)
        self.assertEqual('legacy', result['profile'])
        self.assertEqual((self.root / '.env.example').read_text() + M.MARKER + '=legacy\n', M.render(self.root))
        self.assertFalse(result['existingSettingsWillBeRewritten'])
        self.assertFalse(result['minimumHostMemoryEstablished'])
        self.assertFalse(result['wholePlatformInstallationProven'])
        self.assertFalse((self.root / '.env').exists())

    def test_compact_template_sets_caches_and_caps_together_without_touching_secret_placeholders(self):
        raw = M.render(self.root, 'compact')
        for key, value in M.COMPACT['database'].items():
            self.assertEqual(1, raw.splitlines().count(key + '=' + value))
        for key in ['POSTGRES_PASSWORD', 'MARIADB_ROOT_PASSWORD', 'MSSQL_SA_PASSWORD']:
            self.assertIn(key + '=<generate-a-strong-password>', raw)
        self.assertNotIn('POSTGRES_WORK_MEM=', raw)
        report = M.cache_check(self.root, 'compact', environment={})
        self.assertEqual(256 * 1024**2, report['engines']['mariaDb']['bufferPoolBytes'])
        self.assertEqual(2048 * 1024**2, report['engines']['sqlServer']['serverMemoryLimitBytes'])
        self.assertFalse((self.root / '.env').exists())

    def test_compact_identity_template_follows_root_marker(self):
        self.private('compact')
        raw = M.render(self.root, kind='authentik')
        self.assertIn('AUTHENTIK_SERVER_MEMORY_LIMIT=1536m\n', raw)
        self.assertIn('AUTHENTIK_WORKER_MEMORY_LIMIT=1536m\n', raw)
        self.assertIn('AUTHENTIK_SECRET_KEY=<generate-a-long-random-secret>', raw)
        self.assertIn(M.MARKER + '=compact\n', raw)

    def test_existing_legacy_or_compact_is_preserved_and_conflicting_selection_refuses(self):
        for stored in [None, 'legacy', 'compact']:
            with self.subTest(stored=stored):
                self.private(stored)
                private = self.root / '.env'
                before = private.read_bytes(), private.stat().st_ino, private.stat().st_mtime_ns
                expected = stored or 'legacy'
                self.assertEqual(expected, M.plan(self.root)['profile'])
                self.assertEqual(expected, M.plan(self.root, expected)['profile'])
                with self.assertRaisesRegex(M.Rejected, 'EXISTING_SETTINGS_CONFLICT'):
                    M.plan(self.root, 'compact' if expected == 'legacy' else 'legacy')
                with self.assertRaisesRegex(M.Rejected, 'ALREADY_EXISTS'):
                    M.render(self.root)
                self.assertEqual(before, (private.read_bytes(), private.stat().st_ino, private.stat().st_mtime_ns))

    def test_existing_identity_cannot_be_silently_mixed_or_rewritten(self):
        self.private(identity=True)
        with self.assertRaisesRegex(M.Rejected, 'IDENTITY_SETTINGS_CONFLICT'):
            M.plan(self.root, 'compact')
        self.assertEqual('legacy', M.plan(self.root)['profile'])
        with self.assertRaisesRegex(M.Rejected, 'ALREADY_EXISTS'):
            M.render(self.root, kind='authentik')

    def test_missing_half_private_environment_refuses(self):
        self.private('compact'); (self.root / '.images.env').unlink()
        with self.assertRaisesRegex(M.Rejected, 'ENVIRONMENT_INCOMPLETE'):
            M.plan(self.root)
        (self.root / '.env').unlink()
        shutil.copy2(self.root / '.images.env.example', self.root / '.images.env')
        with self.assertRaisesRegex(M.Rejected, 'ENVIRONMENT_INCOMPLETE'):
            M.plan(self.root)

    def test_literals_multiline_duplicates_and_unknown_names_never_execute(self):
        self.private()
        private = self.root / '.env'
        marker = self.root / 'never-created'
        for value in ['$(touch ' + str(marker) + ')', 'other', '', 'compact\n' + M.MARKER + '=legacy']:
            private.write_text(M.MARKER + '=' + value + '\n')
            with self.assertRaises(ValueError): M.plan(self.root)
        private.write_text('SECRET="line\n' + M.MARKER + '=compact\nend"\n')
        self.assertEqual('legacy', M.plan(self.root)['profile'])
        self.assertFalse(marker.exists())
        with self.assertRaisesRegex(M.Rejected, 'UNKNOWN'): M.plan(self.root, '$(id)')

    def test_private_links_and_world_readable_modes_refuse(self):
        self.private(); private = self.root / '.env'; private.chmod(0o644)
        with self.assertRaises(ValueError): M.plan(self.root)
        private.unlink(); private.symlink_to(self.root / '.env.example')
        with self.assertRaises(ValueError): M.plan(self.root)

    def test_duplicate_or_incomplete_public_templates_refuse_without_creating_files(self):
        template = self.root / '.env.example'
        original = template.read_text()
        for raw in [original + 'POSTGRES_SHARED_BUFFERS=1GB\n', original.replace('MSSQL_MEMORY_LIMIT=28g\n', '')]:
            template.write_text(raw)
            with self.assertRaisesRegex(M.Rejected, 'TEMPLATE_'):
                M.render(self.root, 'compact')
            self.assertFalse((self.root / '.env').exists())

    def test_fresh_compact_export_conflicts_refuse_but_matching_values_are_valid(self):
        report = M.cache_check(self.root, 'compact', environment={'MSSQL_MEMORY_LIMIT': '3g'})
        self.assertEqual('compact', report['profile'])
        with self.assertRaisesRegex(M.Rejected, 'EXPORTED_SETTINGS_CONFLICT'):
            M.cache_check(self.root, 'compact', environment={'MSSQL_MEMORY_LIMIT': '28g'})
        with self.assertRaisesRegex(M.Rejected, 'EXPORTED_SETTINGS_CONFLICT'):
            M.cache_check(self.root, 'compact', environment={'AUTHENTIK_SERVER_MEMORY_LIMIT': '2g'})

    def test_real_generator_publishes_compact_once_and_keeps_private_bytes_on_replay(self):
        boot = self.root / 'bootstrap'; boot.mkdir()
        for name in ['generate-env.sh', 'storage-layout.py', 'resource-profile.py', 'resource-tuning.py']:
            raw = (ROOT / 'bootstrap' / name).read_text()
            raw = raw.replace('/etc/database-platform/storage-layout.json', str(self.root / 'never-configured.json'))
            (boot / name).write_text(raw)
        args = ['bash', str(boot / 'generate-env.sh'), '--resource-profile', 'compact',
                '--runtime-root', '/srv/' + self.root.name + '/runtime',
                '--backup-root', '/srv/' + self.root.name + '/archive']
        result = subprocess.run(args, capture_output=True, text=True, timeout=15)
        self.assertEqual(0, result.returncode, result.stderr)
        private = self.root / '.env'; before = private.read_bytes(), private.stat().st_ino, private.stat().st_mtime_ns
        self.assertEqual(0o600, private.stat().st_mode & 0o777)
        self.assertNotIn('<generate-', private.read_text())
        self.assertNotIn(private.read_text(), result.stdout + result.stderr)
        self.assertEqual('compact', M.plan(self.root)['profile'])
        self.assertEqual(256 * 1024**2, M.cache_check(self.root, environment={})['engines']['mariaDb']['bufferPoolBytes'])
        result = subprocess.run(args, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(0, result.returncode)
        self.assertEqual(before, (private.read_bytes(), private.stat().st_ino, private.stat().st_mtime_ns))


@unittest.skipUnless(os.geteuid() == 0, 'Actual installer refusal requires an isolated root environment')
class ProfileInstallerOrderingTests(unittest.TestCase):
    def test_profile_conflicts_and_exported_cache_conflicts_refuse_before_mutation(self):
        for kind in ['unknown', 'existing-legacy', 'fresh-export-conflict']:
            with self.subTest(kind=kind), tempfile.TemporaryDirectory(prefix='db-profile-order-') as folder:
                root = Path(folder)
                (root / 'bootstrap').mkdir(); (root / 'scripts').mkdir(); (root / 'bin').mkdir()
                for name in ['install-dependencies.sh', 'resource-profile.py', 'resource-tuning.py', 'storage-layout.py']:
                    shutil.copy2(ROOT / 'bootstrap' / name, root / 'bootstrap' / name)
                shutil.copy2(ROOT / '.env.example', root / '.env.example')
                (root / 'scripts/storage.sh').write_text('printf reached > "$repo_root/mutation-reached"\nreturn 1\n')
                docker = root / 'bin/docker'; docker.write_text('#!/bin/sh\n[ "$*" = "compose version" ]\n'); docker.chmod(0o700)
                environment = {'PATH': str(root / 'bin') + ':' + os.environ['PATH'], 'LANG': 'C'}
                arguments = ['--resource-profile', 'compact']
                if kind == 'unknown': arguments[-1] = 'unknown'
                if kind == 'existing-legacy':
                    shutil.copy2(ROOT / '.env.example', root / '.env'); (root / '.env').chmod(0o600)
                    shutil.copy2(ROOT / '.images.env.example', root / '.images.env')
                if kind == 'fresh-export-conflict': environment['MSSQL_MEMORY_LIMIT'] = '28g'
                before = {str(p.relative_to(root)): (p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns)
                          for p in root.rglob('*') if p.is_file()}
                result = subprocess.run(['bash', str(root / 'bootstrap/install-dependencies.sh'), *arguments],
                                        env=environment, capture_output=True, text=True, timeout=15)
                self.assertNotEqual(0, result.returncode)
                self.assertFalse((root / 'mutation-reached').exists())
                self.assertEqual(before, {str(p.relative_to(root)): (p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns)
                                          for p in root.rglob('*') if p.is_file()})

    def test_identity_profile_conflict_refuses_before_storage_and_database_calls(self):
        with tempfile.TemporaryDirectory(prefix='db-profile-auth-order-') as folder:
            root = Path(folder)
            for directory in ['bootstrap', 'scripts', 'authentik/scripts']: (root / directory).mkdir(parents=True)
            for name in ['resource-profile.py', 'resource-tuning.py', 'storage-layout.py']:
                shutil.copy2(ROOT / 'bootstrap' / name, root / 'bootstrap' / name)
            shutil.copy2(ROOT / 'authentik/scripts/provision.sh', root / 'authentik/scripts/provision.sh')
            (root / '.env').write_text(M.MARKER + '=compact\n'); (root / '.env').chmod(0o600)
            shutil.copy2(ROOT / '.images.env.example', root / '.images.env')
            (root / 'authentik/.env').write_text('SYNTHETIC_SECRET=do-not-output-this\n'); (root / 'authentik/.env').chmod(0o600)
            (root / 'scripts/storage.sh').write_text('printf reached > "$repo_root/mutation-reached"\nexit 1\n')
            before = {str(p.relative_to(root)): (p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns)
                      for p in root.rglob('*') if p.is_file()}
            result = subprocess.run(['bash', str(root / 'authentik/scripts/provision.sh')], capture_output=True, text=True, timeout=15)
            self.assertEqual(1, result.returncode)
            self.assertEqual('DB_PROFILE_IDENTITY_SETTINGS_CONFLICT', result.stderr.strip())
            self.assertNotIn('do-not-output-this', result.stdout + result.stderr)
            self.assertEqual(before, {str(p.relative_to(root)): (p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns)
                                      for p in root.rglob('*') if p.is_file()})


if __name__ == '__main__':
    unittest.main()
