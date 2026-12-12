#!/usr/bin/env python3
"""Read-only engine cache checks; never evaluate dotenv or rewrite private settings."""
import argparse
from decimal import Decimal
import importlib.util
import json
import os
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True
REPOSITORY = Path(__file__).resolve().parents[1]
MIB = 1024 ** 2
GIB = 1024 ** 3
ENGINES = {'sqlServer': 'MSSQL', 'postgres': 'POSTGRES', 'mariaDb': 'MARIADB',
           'mongoDb': 'MONGODB', 'valkey': 'VALKEY', 'valkey72': 'VALKEY72'}
DEFAULTS = {'POSTGRES_SHARED_BUFFERS': '8GB', 'POSTGRES_EFFECTIVE_CACHE_SIZE': '24GB',
            'POSTGRES_MAINTENANCE_WORK_MEM': '1GB',
            'POSTGRES_MAX_CONNECTIONS': '200', 'MONGODB_WIREDTIGER_CACHE_SIZE_GB': '8'}
REQUIRED = {name + '_MEMORY_LIMIT' for name in ENGINES.values()} | {
    'MSSQL_MEMORY_LIMIT_MB', 'VALKEY_MAXMEMORY', 'VALKEY72_MAXMEMORY'}
KEYS = REQUIRED | set(DEFAULTS) | {'MARIADB_INNODB_BUFFER_POOL_SIZE'}


class Rejected(ValueError):
    pass


def require(value, code='DB_RESOURCE_SETTINGS_INVALID'):
    if not value:
        raise Rejected(code)


def reader():
    spec = importlib.util.spec_from_file_location('resource_storage_reader', REPOSITORY / 'bootstrap/storage-layout.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.read_file


def read(file, owners, *, public=False, read_file=None):
    try:
        return (read_file or reader())(file, owners, public=public)
    except (ValueError, OSError):
        raise Rejected('DB_RESOURCE_FILE_UNSAFE') from None


def literal(value):
    value = value.strip()
    if value[:1] in ('"', "'"):
        match = re.fullmatch(r'''(['"])([^'"]*)\1(?:\s+\#.*)?''', value)
        require(match is not None, 'DB_RESOURCE_LITERAL_REQUIRED')
        return match[2]
    return value.split(' #', 1)[0].strip()


def assignments(raw):
    values = {}
    quote = None
    for line in raw.decode('utf-8').splitlines():
        if quote is not None:
            if re.search(r'(?<!\\)' + re.escape(quote), line):
                quote = None
            continue
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        key, separator, value = line.partition('=')
        key, value = key.strip(), value.strip()
        if key in KEYS:
            require(separator and key not in values, 'DB_RESOURCE_DUPLICATE_SETTING')
            values[key] = literal(value)
        elif separator and value[:1] in ('"', "'"):
            if re.search(r'(?<!\\)' + re.escape(value[0]), value[1:]) is None:
                quote = value[0]
    require(quote is None, 'DB_RESOURCE_UNTERMINATED_VALUE')
    return values


def settings(repository=REPOSITORY, *, environment=None, read_file=None):
    repository = Path(repository)
    require(repository.is_dir() and repository.resolve(strict=True) == repository, 'DB_RESOURCE_REPOSITORY_UNSAFE')
    owners = {0, repository.stat().st_uid}
    raw = read(repository / '.env', owners, read_file=read_file)
    source = 'existing-private-settings'
    if raw is None:
        raw = read(repository / '.env.example', owners, public=True, read_file=read_file)
        source = 'source-defaults'
    require(raw is not None, 'DB_RESOURCE_SETTINGS_MISSING')
    values = assignments(raw)
    # Never fill missing existing limits from a newer public template.
    require(REQUIRED <= values.keys(), 'DB_RESOURCE_SETTINGS_INCOMPLETE')
    exported = os.environ if environment is None else environment
    overridden = False
    for key in KEYS:
        if key in exported:
            values[key] = exported[key]
            overridden = True
    if overridden:
        source += '+exported-settings'
    for key, value in DEFAULTS.items():
        # The new optional Compose parameters use the same :- empty fallback.
        if not values.get(key):
            values[key] = value
    return values, source


def integer(value, *, maximum=2 ** 48):
    require(isinstance(value, str) and re.fullmatch(r'[1-9][0-9]{0,15}', value) is not None,
            'DB_RESOURCE_POSITIVE_INTEGER_REQUIRED')
    result = int(value)
    require(result <= maximum, 'DB_RESOURCE_VALUE_LIMIT')
    return result


def container_memory(value):
    require(isinstance(value, str), 'DB_RESOURCE_MEMORY_LITERAL_REQUIRED')
    match = re.fullmatch(r'([1-9][0-9]{0,15})([kmgt]?b?)', value.lower())
    require(match is not None, 'DB_RESOURCE_MEMORY_LITERAL_REQUIRED')
    suffix = match[2].removesuffix('b')
    size = int(match[1]) * 1024 ** ('kmgt'.index(suffix) + 1 if suffix else 0)
    require(size <= 2 ** 50, 'DB_RESOURCE_VALUE_LIMIT')
    return size


def postgres_memory(value):
    # Explicit units avoid confusing PG block/KB defaults with byte counts.
    require(isinstance(value, str), 'DB_RESOURCE_POSTGRES_UNIT_REQUIRED')
    match = re.fullmatch(r'([1-9][0-9]{0,15})(kB|MB|GB|TB)', value)
    require(match is not None, 'DB_RESOURCE_POSTGRES_UNIT_REQUIRED')
    result = int(match[1]) * {'kB': 1024, 'MB': MIB, 'GB': GIB, 'TB': 1024 ** 4}[match[2]]
    require(result <= 2 ** 50, 'DB_RESOURCE_VALUE_LIMIT')
    return result


def maria_memory(value):
    require(isinstance(value, str), 'DB_RESOURCE_MARIADB_BUFFER_INVALID')
    match = re.fullmatch(r'([1-9][0-9]{0,15})([kKmMgG]?)', value)
    require(match is not None, 'DB_RESOURCE_MARIADB_BUFFER_INVALID')
    result = int(match[1]) * {'': 1, 'k': 1024, 'm': MIB, 'g': GIB}[match[2].lower()]
    require(result <= 2 ** 50, 'DB_RESOURCE_VALUE_LIMIT')
    return result


def maria_config(repository, *, read_file=None):
    repository = Path(repository)
    raw = read(repository / 'mariaDb/config/50-server.cnf', {0, repository.stat().st_uid},
               public=True, read_file=read_file)
    require(raw is not None, 'DB_RESOURCE_MARIADB_CONFIG_MISSING')
    found = []
    for line in raw.decode('utf-8').splitlines():
        if line.lstrip().startswith(('#', ';')):
            continue
        match = re.fullmatch(r'\s*innodb_buffer_pool_size\s*=\s*([^#;]+)(?:[#;].*)?', line, re.I)
        if match:
            found.append(literal(match[1]))
    require(len(found) == 1, 'DB_RESOURCE_MARIADB_CONFIG_AMBIGUOUS')
    return maria_memory(found[0])


def valkey_memory(value):
    require(isinstance(value, str), 'DB_RESOURCE_VALKEY_MEMORY_INVALID')
    match = re.fullmatch(r'([1-9][0-9]{0,15})((?:[kmg]b?)?)', value.lower())
    require(match is not None, 'DB_RESOURCE_VALKEY_MEMORY_INVALID')
    # Valkey's k/m/g are decimal; kb/mb/gb are binary. Docker uses binary.
    scale = {'': 1, 'k': 1000, 'kb': 1024, 'm': 1000 ** 2,
             'mb': MIB, 'g': 1000 ** 3, 'gb': GIB}[match[2]]
    result = int(match[1]) * scale
    require(result <= 2 ** 50, 'DB_RESOURCE_VALUE_LIMIT')
    return result


def validate(values, *, repository=REPOSITORY, engines=None, read_file=None):
    selected = tuple(ENGINES) if engines is None else tuple(engines)
    require(selected and set(selected) <= ENGINES.keys())
    result = {}
    for engine in selected:
        prefix = ENGINES[engine]
        limit = container_memory(values[prefix + '_MEMORY_LIMIT'])
        item = {'containerMemoryLimitBytes': limit}
        if engine == 'sqlServer':
            inner = integer(values['MSSQL_MEMORY_LIMIT_MB']) * MIB
            require(inner < limit, 'DB_RESOURCE_SQL_MEMORY_EXCEEDS_CONTAINER')
            item['serverMemoryLimitBytes'] = inner
        elif engine == 'postgres':
            buffers = postgres_memory(values['POSTGRES_SHARED_BUFFERS'])
            maintenance = postgres_memory(values['POSTGRES_MAINTENANCE_WORK_MEM'])
            hint = postgres_memory(values['POSTGRES_EFFECTIVE_CACHE_SIZE'])
            connections = integer(values['POSTGRES_MAX_CONNECTIONS'], maximum=10000)
            require(connections >= 4 and buffers >= 128 * 1024 and maintenance >= MIB,
                    'DB_RESOURCE_POSTGRES_VALUE_TOO_SMALL')
            require(buffers + maintenance < limit,
                    'DB_RESOURCE_POSTGRES_MEMORY_EXCEEDS_CONTAINER')
            item.update(sharedBuffersBytes=buffers, maintenanceWorkMemBytes=maintenance,
                        maxConnections=connections,
                        effectiveCacheSizeHintBytes=hint, effectiveCacheSizeIsAllocation=False,
                        concurrentWorkMemoryNotReserved=True)
        elif engine == 'mariaDb':
            explicit = values.get('MARIADB_INNODB_BUFFER_POOL_SIZE', '')
            size = maria_memory(explicit) if explicit else maria_config(repository, read_file=read_file)
            require(size < limit, 'DB_RESOURCE_MARIADB_BUFFER_EXCEEDS_CONTAINER')
            item.update(bufferPoolBytes=size, existingOptionFilePreserved=not bool(explicit))
        elif engine == 'mongoDb':
            value = values['MONGODB_WIREDTIGER_CACHE_SIZE_GB']
            require(isinstance(value, str) and re.fullmatch(r'[0-9]{1,5}(?:\.[0-9]{1,6})?', value),
                    'DB_RESOURCE_MONGODB_CACHE_INVALID')
            cache = Decimal(value)
            require(Decimal('0.25') <= cache <= Decimal('10000'), 'DB_RESOURCE_MONGODB_CACHE_INVALID')
            size = int(cache * GIB)
            require(size < limit, 'DB_RESOURCE_MONGODB_CACHE_EXCEEDS_CONTAINER')
            item['wiredTigerCacheBytes'] = size
        else:
            size = valkey_memory(values[prefix + '_MAXMEMORY'])
            require(size < limit, 'DB_RESOURCE_VALKEY_MEMORY_EXCEEDS_CONTAINER')
            item.update(maxMemoryBytes=size, forkMemoryNotReserved=True)
        result[engine] = item
    return {'schemaVersion': 1, 'scope': 'engine-cache-and-container-limit-check', 'engines': result,
            'memoryLimitsAreReservations': False, 'wholeHostAdmissionEstablished': False,
            'minimumHostMemoryEstablished': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('check',))
    parser.add_argument('--engine', choices=tuple(ENGINES))
    args = parser.parse_args()
    values, source = settings()
    report = validate(values, engines=[args.engine] if args.engine else None)
    report['source'] = source
    print(json.dumps(report, sort_keys=True, separators=(',', ':')))


if __name__ == '__main__':
    try:
        main()
    except (Rejected, UnicodeError, OSError, KeyError):
        error = sys.exc_info()[1]
        code = str(error) if isinstance(error, Rejected) else 'DB_RESOURCE_SETTINGS_INVALID'
        print(code, file=sys.stderr)
        sys.exit(1)
