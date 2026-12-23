"""Real private-file reads and rendered Compose/official-entrypoint contracts."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('resource_tuning_test', ROOT / 'bootstrap/resource-tuning.py')
M = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(M)


def fixture(root, *, private=False, legacy=False):
    text = (ROOT / '.env.example').read_text()
    if legacy:
        text = '\n'.join(line for line in text.splitlines() if line.partition('=')[0] not in M.DEFAULTS) + '\n'
    p = root / ('.env' if private else '.env.example')
    p.write_text(text + '\nPRIVATE_TOKEN=DO_NOT_OUTPUT_THIS_TOKEN\n')
    p.chmod(0o600 if private else 0o644)
    config = root / 'mariaDb/config/50-server.cnf'
    config.parent.mkdir(parents=True)
    config.write_text('[mysqld]\ninnodb_buffer_pool_size = 8G\n')
    config.chmod(0o644)
    return p


class ResourceTuningTests(unittest.TestCase):
    def test_public_defaults_match_legacy_engine_sizes_and_are_not_host_admission(self):
        values, source = M.settings(ROOT, environment={})
        result = M.validate(values, repository=ROOT)
        self.assertEqual('source-defaults', source)
        self.assertEqual(8 * M.GIB, result['engines']['postgres']['sharedBuffersBytes'])
        self.assertEqual(8 * M.GIB, result['engines']['mariaDb']['bufferPoolBytes'])
        self.assertEqual(8 * M.GIB, result['engines']['mongoDb']['wiredTigerCacheBytes'])
        self.assertFalse(result['engines']['postgres']['effectiveCacheSizeIsAllocation'])
        self.assertTrue(result['engines']['mariaDb']['existingOptionFilePreserved'])
        self.assertFalse(result['wholeHostAdmissionEstablished'])
        self.assertFalse(result['minimumHostMemoryEstablished'])

    def test_old_private_settings_keep_fallbacks_and_custom_maria_file_without_any_write(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); private = fixture(root, private=True, legacy=True)
            config = root / 'mariaDb/config/50-server.cnf'
            config.write_text('[mysqld]\ninnodb_buffer_pool_size = 4G # local tuning\n')
            before = [(p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns, p.stat().st_mode) for p in [private, config]]
            values, source = M.settings(root, environment={})
            result = M.validate(values, repository=root)
            self.assertEqual('existing-private-settings', source)
            self.assertEqual(8 * M.GIB, result['engines']['postgres']['sharedBuffersBytes'])
            self.assertEqual(4 * M.GIB, result['engines']['mariaDb']['bufferPoolBytes'])
            self.assertNotIn('DO_NOT_OUTPUT', json.dumps(result))
            self.assertEqual(before, [(p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns, p.stat().st_mode) for p in [private, config]])

    def test_existing_incomplete_private_limits_never_fall_back_to_public_defaults(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); p = fixture(root)
            private = root / '.env'; private.write_text('PRIVATE_TOKEN=DO_NOT_OUTPUT_THIS_TOKEN\n'); private.chmod(0o600)
            with self.assertRaisesRegex(M.Rejected, 'INCOMPLETE'):
                M.settings(root, environment={})
            self.assertTrue(p.exists())

    def test_lower_per_engine_shape_and_export_priority_are_read_only(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); p = fixture(root, private=True)
            before = p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns
            exported = {'MSSQL_MEMORY_LIMIT': '3g', 'MSSQL_MEMORY_LIMIT_MB': '2048',
                'POSTGRES_MEMORY_LIMIT': '1536m', 'POSTGRES_SHARED_BUFFERS': '256MB',
                'POSTGRES_MAINTENANCE_WORK_MEM': '64MB', 'POSTGRES_EFFECTIVE_CACHE_SIZE': '24GB',
                'MARIADB_MEMORY_LIMIT': '1g', 'MARIADB_INNODB_BUFFER_POOL_SIZE': '256M',
                'MONGODB_MEMORY_LIMIT': '1g', 'MONGODB_WIREDTIGER_CACHE_SIZE_GB': '0.25',
                'VALKEY_MEMORY_LIMIT': '512m', 'VALKEY_MAXMEMORY': '128mb',
                'VALKEY72_MEMORY_LIMIT': '384m', 'VALKEY72_MAXMEMORY': '96mb'}
            values, source = M.settings(root, environment=exported)
            result = M.validate(values, repository=root)
            self.assertEqual('existing-private-settings+exported-settings', source)
            self.assertEqual(256 * M.MIB, result['engines']['mariaDb']['bufferPoolBytes'])
            self.assertFalse(result['engines']['mariaDb']['existingOptionFilePreserved'])
            self.assertEqual(256 * M.MIB, result['engines']['mongoDb']['wiredTigerCacheBytes'])
            self.assertGreater(result['engines']['postgres']['effectiveCacheSizeHintBytes'], 1536 * M.MIB)
            self.assertFalse(result['engines']['postgres']['effectiveCacheSizeIsAllocation'])
            self.assertEqual(before, (p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns))

    def test_optional_empty_values_match_compose_fallbacks(self):
        values, _ = M.settings(ROOT, environment={key: '' for key in M.DEFAULTS})
        self.assertTrue(M.validate(values, repository=ROOT)['engines'])

    def test_cache_cannot_equal_or_exceed_its_container_limit(self):
        base, _ = M.settings(ROOT, environment={})
        for key, value in [('MSSQL_MEMORY_LIMIT_MB', '28672'), ('POSTGRES_SHARED_BUFFERS', '32GB'),
                ('POSTGRES_MAINTENANCE_WORK_MEM', '32GB'), ('MARIADB_INNODB_BUFFER_POOL_SIZE', '16G'),
                ('MONGODB_WIREDTIGER_CACHE_SIZE_GB', '16'), ('VALKEY_MAXMEMORY', '6gb'),
                ('VALKEY72_MAXMEMORY', '4gb')]:
            with self.subTest(key=key), self.assertRaisesRegex(M.Rejected, 'EXCEEDS_CONTAINER'):
                M.validate(dict(base, **{key: value}), repository=ROOT)

    def test_engine_units_follow_their_own_rules(self):
        self.assertEqual(1000000000, M.valkey_memory('1g'))
        self.assertEqual(M.GIB, M.valkey_memory('1gB'))
        self.assertEqual(M.GIB, M.container_memory('1g'))
        self.assertEqual(1024, M.postgres_memory('1kB'))
        self.assertEqual(M.GIB, M.maria_memory('1g'))
        with self.assertRaisesRegex(M.Rejected, 'POSTGRES_UNIT'):
            M.postgres_memory('8192')

    def test_literals_reject_expressions_zero_negative_nonfinite_and_oversized_values(self):
        for function, values in [(M.container_memory, ['0', '-1g', '1.5g', '${LIMIT}', '1g;true', '9' * 100]),
                (M.postgres_memory, ['1gb', '0GB', '8192', '1GB\n2GB']),
                (M.maria_memory, ['0', '8GB', '1G --help', '$(false)']),
                (M.valkey_memory, ['0', '1b', 'nan', '1.5gb'])]:
            for value in values:
                with self.subTest(function=function.__name__, value=value), self.assertRaises(M.Rejected):
                    function(value)

    def test_mongo_range_and_postgres_connection_limits(self):
        base, _ = M.settings(ROOT, environment={})
        for key, values in [('MONGODB_WIREDTIGER_CACHE_SIZE_GB', ['0.249', '10001', 'NaN', 'Infinity', '1e0']),
                            ('POSTGRES_MAX_CONNECTIONS', ['0', '3', '10001', '2.5'])]:
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(M.Rejected):
                    M.validate(dict(base, **{key: value}), repository=ROOT)

    def test_multiline_other_values_cannot_override_resource_keys(self):
        raw = b'PRIVATE="first\nMARIADB_INNODB_BUFFER_POOL_SIZE=1G\nlast"\nMARIADB_INNODB_BUFFER_POOL_SIZE=256M\n'
        self.assertEqual({'MARIADB_INNODB_BUFFER_POOL_SIZE': '256M'}, M.assignments(raw))
        with self.assertRaisesRegex(M.Rejected, 'UNTERMINATED'):
            M.assignments(b'PRIVATE="no closing quote\n')
        with self.assertRaisesRegex(M.Rejected, 'DUPLICATE'):
            M.assignments(b'VALKEY_MAXMEMORY=1gb\nVALKEY_MAXMEMORY=2gb\n')

    def test_unsafe_modes_links_and_aliases_are_rejected_by_actual_reader(self):
        for unsafe in ['mode', 'symlink', 'hardlink', 'parent-alias']:
            with self.subTest(unsafe=unsafe), tempfile.TemporaryDirectory() as folder:
                root = Path(folder); p = fixture(root, private=True)
                if unsafe == 'mode':
                    p.chmod(0o644)
                elif unsafe == 'symlink':
                    p.rename(root / 'real'); p.symlink_to(root / 'real')
                elif unsafe == 'hardlink':
                    os.link(p, root / 'other')
                else:
                    alias = root / 'alias'; alias.symlink_to(root, target_is_directory=True); root = alias
                with self.assertRaises(M.Rejected):
                    M.settings(root, environment={})

    def test_ambiguous_or_missing_maria_file_is_not_silently_replaced(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); fixture(root)
            values, _ = M.settings(root, environment={})
            p = root / 'mariaDb/config/50-server.cnf'
            for content in ['[mysqld]\n', 'innodb_buffer_pool_size=1G\ninnodb_buffer_pool_size=2G\n']:
                p.write_text(content)
                with self.assertRaisesRegex(M.Rejected, 'AMBIGUOUS'):
                    M.validate(values, repository=root)
            p.unlink()
            with self.assertRaisesRegex(M.Rejected, 'CONFIG_MISSING'):
                M.validate(values, repository=root)
            self.assertEqual(256 * M.MIB, M.validate(dict(values, MARIADB_INNODB_BUFFER_POOL_SIZE='256M'), repository=root)['engines']['mariaDb']['bufferPoolBytes'])


@unittest.skipUnless(os.geteuid() == 0, 'Actual full-installer ordering requires an isolated root test environment')
class FullInstallerOrderingTests(unittest.TestCase):
    def test_invalid_tuning_refuses_before_storage_or_credential_mutation(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); private = fixture(root, private=True)
            private.write_text(private.read_text().replace('MSSQL_MEMORY_LIMIT=28g', 'MSSQL_MEMORY_LIMIT=1g'))
            images = root / '.images.env'
            images.write_bytes((ROOT / '.images.env.example').read_bytes()); images.chmod(0o644)
            before = private.read_bytes(), private.stat().st_ino, private.stat().st_mtime_ns
            (root / 'bootstrap').mkdir(); (root / 'scripts').mkdir(); (root / 'bin').mkdir()
            for name in ['install-dependencies.sh', 'resource-tuning.py', 'resource-profile.py', 'storage-layout.py']:
                shutil.copy2(ROOT / 'bootstrap' / name, root / 'bootstrap' / name)
            # A misordered or missing check reaches only this owned sentinel,
            # never the host registration or real environment generator.
            (root / 'scripts/storage.sh').write_text('printf reached > "$repo_root/mutation-reached"\nreturn 1\n')
            for name, body in [('docker', '[ "$*" = "compose version" ]'), ('jq', 'exit 0')]:
                p = root / 'bin' / name; p.write_text('#!/bin/sh\n' + body + '\n'); p.chmod(0o700)
            result = subprocess.run(['/bin/bash', str(root / 'bootstrap/install-dependencies.sh')],
                env={'PATH': str(root / 'bin') + ':' + os.environ['PATH'], 'LANG': 'C'},
                capture_output=True, text=True, timeout=15)
            self.assertEqual(1, result.returncode)
            self.assertEqual('DB_RESOURCE_SQL_MEMORY_EXCEEDS_CONTAINER', result.stderr.strip())
            self.assertNotIn('DO_NOT_OUTPUT_THIS_TOKEN', result.stdout + result.stderr)
            self.assertFalse((root / 'mutation-reached').exists())
            self.assertEqual((ROOT / '.images.env.example').read_bytes(), images.read_bytes())
            self.assertEqual(before, (private.read_bytes(), private.stat().st_ino, private.stat().st_mtime_ns))


@unittest.skipUnless(shutil.which('docker'), 'Docker Compose client is needed to render actual service models')
class RenderedComposeTests(unittest.TestCase):
    def render(self, engine, overrides=None, *, legacy=False):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); p = fixture(root, private=True, legacy=legacy)
            remaining = dict(overrides or {})
            lines = []
            for line in p.read_text().splitlines():
                key = line.partition('=')[0]
                lines.append(f'{key}={remaining.pop(key)}' if key in remaining else line)
            p.write_text('\n'.join(lines) + '\n' + ''.join(f'{k}={v}\n' for k, v in remaining.items()))
            M.validate(M.settings(root, environment={})[0], repository=root, engines=[engine])
            images = root / 'images.env'; images.write_bytes((ROOT / '.images.env.example').read_bytes())
            config = root / 'docker-config'; config.mkdir()
            environment = {'PATH': os.environ['PATH'], 'DOCKER_CONFIG': str(config), 'LANG': 'C'}
            result = subprocess.run(['docker', 'compose', '--env-file', str(images), '--env-file', str(p),
                '-f', str(ROOT / engine / 'compose.yml'), 'config', '--format', 'json'],
                capture_output=True, text=True, env=environment, cwd=root, timeout=30)
            self.assertEqual(0, result.returncode, result.stderr)
            return json.loads(result.stdout)['services']

    def test_actual_postgres_legacy_fallback_and_explicit_cache_values(self):
        legacy = self.render('postgres', legacy=True)['postgres']['command']
        self.assertIn('shared_buffers=8GB', legacy)
        self.assertIn('effective_cache_size=24GB', legacy)
        self.assertIn('maintenance_work_mem=1GB', legacy)
        self.assertIn('max_connections=200', legacy)
        self.assertFalse(any(arg.startswith('work_mem=') for arg in legacy))
        current = self.render('postgres', {'POSTGRES_SHARED_BUFFERS': '256MB',
            'POSTGRES_MAINTENANCE_WORK_MEM': '64MB', 'POSTGRES_MAX_CONNECTIONS': '100'})['postgres']['command']
        self.assertIn('shared_buffers=256MB', current)
        self.assertIn('maintenance_work_mem=64MB', current)
        self.assertIn('max_connections=100', current)

    def test_actual_mongo_cache_model(self):
        self.assertEqual('8', self.render('mongoDb', legacy=True)['mongodb']['command'][-1])
        self.assertEqual('0.25', self.render('mongoDb', {'MONGODB_WIREDTIGER_CACHE_SIZE_GB': '0.25'})['mongodb']['command'][-1])

    def test_mongo_healthcheck_executes_the_probe_in_place(self):
        for legacy in (True, False):
            with self.subTest(legacy=legacy):
                health = self.render('mongoDb', legacy=legacy)['mongodb']['healthcheck']
                mode, probe = health['test']
                self.assertEqual('CMD-SHELL', mode)
                self.assertTrue(probe.startswith('exec flock --nonblock --no-fork /data/db mongosh --quiet --norc admin '))
                self.assertNotIn('--password', probe)
                self.assertIn('db.auth(process.env.MONGO_INITDB_ROOT_USERNAME, process.env.MONGO_INITDB_ROOT_PASSWORD).ok', probe)
                self.assertIn('db.adminCommand("ping").ok', probe)
                self.assertEqual(('10s', '8s', 12, '30s'),
                                 (health['interval'], health['timeout'], health['retries'], health['start_period']))

    def test_maria_keeps_official_initialization_and_existing_mounts(self):
        service = self.render('mariaDb', legacy=True)['mariadb']
        self.assertEqual('', service['environment']['WHALEDECK_MARIADB_BUFFER_POOL_SIZE'])
        self.assertEqual(['/bin/bash', '-euc'], service['entrypoint'][:2])
        self.assertIn('exec /usr/local/bin/docker-entrypoint.sh', service['entrypoint'][2])
        self.assertEqual(3, len(service['volumes']))
        self.assertFalse(service.get('ports'))
        self.assertIn('no-new-privileges:true', service['security_opt'])
        current = self.render('mariaDb', {'MARIADB_INNODB_BUFFER_POOL_SIZE': '256M'})['mariadb']
        self.assertEqual('256M', current['environment']['WHALEDECK_MARIADB_BUFFER_POOL_SIZE'])

    def test_actual_rendered_maria_shell_preserves_arguments_and_rejects_bad_override(self):
        service = self.render('mariaDb', legacy=True)['mariadb']
        # Run the exact rendered program with only its final official executable
        # replaced by an owned argv recorder. This is not DB runtime acceptance.
        # Compose's reusable JSON representation escapes dollars. The daemon
        # receives single dollars after the model is loaded by Compose again.
        serialized = service['entrypoint'][2]
        self.assertIn('$$#', serialized)
        script = serialized.replace('$$', '$')
        with tempfile.TemporaryDirectory() as folder:
            stub = Path(folder) / 'official-entrypoint'
            stub.write_text('#!/usr/bin/env python3\nimport json,sys\nprint(json.dumps(sys.argv[1:]))\n')
            stub.chmod(0o700)
            self.assertEqual(1, script.count('/usr/local/bin/docker-entrypoint.sh'))
            script = script.replace('/usr/local/bin/docker-entrypoint.sh', str(stub))
            for value, arguments, expected in [('', [], ['mariadbd']),
                    ('', ['mariadbd', '--skip-networking'], ['mariadbd', '--skip-networking']),
                    ('256M', ['mariadbd', '--skip-networking'], ['mariadbd', '--skip-networking', '--innodb-buffer-pool-size=256M']),
                    ('256M', ['--help'], ['--help', '--innodb-buffer-pool-size=256M']),
                    ('256M', ['/bin/sh', '-c', 'true'], ['/bin/sh', '-c', 'true']),
                    ('1G --help', ['mariadb', '--help'], ['mariadb', '--help'])]:
                result = subprocess.run(['/bin/bash', '-euc', script, 'test', *arguments],
                    env={'PATH': os.environ['PATH'], 'WHALEDECK_MARIADB_BUFFER_POOL_SIZE': value},
                    capture_output=True, text=True, timeout=10)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(expected, json.loads(result.stdout))
            result = subprocess.run(['/bin/bash', '-euc', script, 'test'],
                env={'PATH': os.environ['PATH'], 'WHALEDECK_MARIADB_BUFFER_POOL_SIZE': '1G --help'},
                capture_output=True, text=True, timeout=10)
            self.assertEqual(2, result.returncode)
            self.assertEqual('', result.stdout)
            self.assertEqual('DB_RESOURCE_MARIADB_BUFFER_INVALID', result.stderr.strip())


if __name__ == '__main__':
    unittest.main()
