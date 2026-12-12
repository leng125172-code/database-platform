#!/usr/bin/env python3
"""Select fresh-install resource templates without rewriting existing settings."""
import sys
sys.dont_write_bytecode = True

import argparse
import importlib.util
import json
import os
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
MARKER = 'DATABASE_PLATFORM_RESOURCE_PROFILE'
SELECTOR = 'DATABASE_PLATFORM_INSTALL_RESOURCE_PROFILE'
PROFILES = ('legacy', 'compact')
# A candidate configuration, not a minimum-RAM or workload support declaration.
COMPACT = {
    'database': {
        'MSSQL_CPU_LIMIT': '2', 'MSSQL_MEMORY_LIMIT': '3g', 'MSSQL_MEMORY_LIMIT_MB': '2048',
        'POSTGRES_CPU_LIMIT': '2', 'POSTGRES_MEMORY_LIMIT': '1536m',
        'POSTGRES_SHARED_BUFFERS': '256MB', 'POSTGRES_EFFECTIVE_CACHE_SIZE': '1GB',
        'POSTGRES_MAINTENANCE_WORK_MEM': '64MB', 'POSTGRES_MAX_CONNECTIONS': '100',
        'MARIADB_CPU_LIMIT': '2', 'MARIADB_MEMORY_LIMIT': '1g',
        'MARIADB_INNODB_BUFFER_POOL_SIZE': '256M',
        'MONGODB_CPU_LIMIT': '2', 'MONGODB_MEMORY_LIMIT': '1g',
        'MONGODB_WIREDTIGER_CACHE_SIZE_GB': '0.25',
        'VALKEY_CPU_LIMIT': '2', 'VALKEY_MEMORY_LIMIT': '512m', 'VALKEY_MAXMEMORY': '128mb',
        'VALKEY72_CPU_LIMIT': '2', 'VALKEY72_MEMORY_LIMIT': '384m', 'VALKEY72_MAXMEMORY': '96mb',
    },
    'authentik': {
        'AUTHENTIK_SERVER_CPU_LIMIT': '2', 'AUTHENTIK_SERVER_MEMORY_LIMIT': '1536m',
        'AUTHENTIK_WORKER_CPU_LIMIT': '2', 'AUTHENTIK_WORKER_MEMORY_LIMIT': '1536m',
    },
}


class Rejected(ValueError):
    pass


def require(condition, code):
    if not condition:
        raise Rejected(code)


def tuning():
    spec = importlib.util.spec_from_file_location('profile_resource_tuning', ROOT / 'bootstrap/resource-tuning.py')
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


def read(repository, relative, *, public=False):
    return tuning().read(repository / relative, {0, repository.stat().st_uid}, public=public)


def marker(raw):
    # Reuse the literal/multiline parser so marker-looking lines inside secrets
    # cannot become profile declarations. Never source or print private dotenv.
    module = tuning()
    module.KEYS = {MARKER}
    value = module.assignments(raw).get(MARKER, 'legacy')
    require(value in PROFILES, 'DB_PROFILE_MARKER_INVALID')
    return value


def plan(repository=ROOT, requested=None):
    repository = Path(repository)
    require(repository.is_dir() and repository.resolve(strict=True) == repository, 'DB_PROFILE_REPOSITORY_UNSAFE')
    require(requested is None or requested in PROFILES, 'DB_PROFILE_UNKNOWN')
    private = read(repository, '.env')
    images = read(repository, '.images.env', public=True)
    identity = read(repository, 'authentik/.env')
    require((private is None) == (images is None), 'DB_PROFILE_ENVIRONMENT_INCOMPLETE')
    selected = marker(private) if private is not None else (requested or 'legacy')
    require(requested is None or requested == selected, 'DB_PROFILE_EXISTING_SETTINGS_CONFLICT')
    if identity is not None:
        require(selected == marker(identity), 'DB_PROFILE_IDENTITY_SETTINGS_CONFLICT')
    return {'schemaVersion': 1, 'profile': selected,
            'source': 'existing-private-settings' if private is not None else 'fresh-template',
            'existingSettingsWillBeRewritten': False,
            'minimumHostMemoryEstablished': False, 'wholePlatformInstallationProven': False}


def render(repository=ROOT, requested=None, kind='database'):
    require(kind in COMPACT, 'DB_PROFILE_TEMPLATE_KIND_INVALID')
    report = plan(repository, requested)
    target = '.env' if kind == 'database' else 'authentik/.env'
    require(read(repository, target) is None, 'DB_PROFILE_TEMPLATE_ALREADY_EXISTS')
    relative = '.env.example' if kind == 'database' else 'authentik/.env.example'
    raw = read(repository, relative, public=True)
    require(raw is not None, 'DB_PROFILE_TEMPLATE_MISSING')
    text = raw.decode('utf-8')
    # Only public templates can enter stdout. Validate unique plain assignment
    # positions before replacing numeric profile values, keeping every secret
    # placeholder and all unrelated template lines unchanged.
    require(marker(raw) == 'legacy', 'DB_PROFILE_SOURCE_MARKER_INVALID')
    replacements = COMPACT[kind] if report['profile'] == 'compact' else {}
    lines = text.splitlines(); found = set()
    for index, line in enumerate(lines):
        key, separator, _ = line.partition('=')
        if separator and key in replacements:
            require(key not in found, 'DB_PROFILE_TEMPLATE_DUPLICATE_SETTING')
            found.add(key); lines[index] = key + '=' + replacements[key]
    missing = set(replacements) - found
    # MariaDB's optional override is intentionally commented in the legacy
    # template. Compact explicitly adds it without modifying the option file.
    require(missing <= {'MARIADB_INNODB_BUFFER_POOL_SIZE'}, 'DB_PROFILE_TEMPLATE_INCOMPLETE')
    lines.extend(key + '=' + replacements[key] for key in sorted(missing))
    # Templates have no marker yet. Reject one rather than creating duplicates.
    require(not re.search(r'^' + MARKER + '=', text, re.M), 'DB_PROFILE_SOURCE_MARKER_INVALID')
    lines.append(MARKER + '=' + report['profile'])
    return '\n'.join(lines) + '\n'


def cache_check(repository=ROOT, requested=None, *, environment=None):
    report = plan(repository, requested)
    module = tuning()
    exported = dict(os.environ if environment is None else environment)
    # Fresh rendering and validation must use exactly the same values. Reject
    # exported conflicts rather than validating one set and persisting another.
    if report['source'] == 'fresh-template' and report['profile'] == 'compact':
        for key, value in (COMPACT['database'] | COMPACT['authentik']).items():
            require(key not in exported or exported[key] == value, 'DB_PROFILE_EXPORTED_SETTINGS_CONFLICT')
            exported[key] = value
    values, source = module.settings(repository, environment=exported)
    result = module.validate(values, repository=repository)
    result.update(profile=report['profile'], source=source)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('check', 'template', 'cache-check'))
    parser.add_argument('--profile', choices=PROFILES)
    parser.add_argument('--kind', choices=tuple(COMPACT), default='database')
    args = parser.parse_args()
    requested = args.profile if args.profile is not None else os.environ.get(SELECTOR) or None
    if args.operation == 'template':
        print(render(ROOT, requested, args.kind), end='')
    elif args.operation == 'cache-check':
        print(json.dumps(cache_check(ROOT, requested), sort_keys=True, separators=(',', ':')))
    else:
        print(json.dumps(plan(ROOT, requested), sort_keys=True, separators=(',', ':')))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, UnicodeError, KeyError) as error:
        # Only our static uppercase codes may enter logs, never paths/content.
        code = str(error)
        safe = isinstance(error, ValueError) and re.fullmatch(r'DB_(?:RESOURCE|PROFILE)_[A-Z_]+', code)
        print(code if safe else 'DB_RESOURCE_PROFILE_REJECTED', file=sys.stderr)
        sys.exit(1)
