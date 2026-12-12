# Engine cache settings and container limits

The PostgreSQL, MariaDB and MongoDB cache settings are configurable independently
of container memory limits. Existing private files are not rewritten. Missing new
PostgreSQL/MongoDB keys retain the previous fixed command values; an unset or empty
MariaDB override leaves `mariaDb/config/50-server.cnf` authoritative.

| Setting | Default / existing fallback | Accepted input |
| --- | --- | --- |
| `POSTGRES_SHARED_BUFFERS` | `8GB` | Positive integer with explicit `kB`, `MB`, `GB` or `TB` |
| `POSTGRES_EFFECTIVE_CACHE_SIZE` | `24GB` | Same explicit units; this is a planner estimate, not an allocation |
| `POSTGRES_MAINTENANCE_WORK_MEM` | `1GB` | Same explicit units |
| `POSTGRES_MAX_CONNECTIONS` | `200` | Integer from 4 to 10000 in this configuration contract |
| `MARIADB_INNODB_BUFFER_POOL_SIZE` | Unset: preserve the option file | Positive byte count or integer with `K`, `M` or `G`, case insensitive |
| `MONGODB_WIREDTIGER_CACHE_SIZE_GB` | `8` | Decimal from `0.25` to `10000`, up to six fractional digits |

No new `work_mem` command override is introduced. PostgreSQL's existing data,
database, role and session configuration continues to control that setting.
See the pinned-major [PostgreSQL 18 resource documentation](https://www.postgresql.org/docs/18/runtime-config-resource.html)
for the distinct block/KB defaults and concurrent allocation behavior; requiring
explicit units here avoids interpreting a unitless number as a byte count.
MongoDB documents its cache range and additional memory consumers in the
[MongoDB 7 configuration reference](https://www.mongodb.com/docs/v7.0/reference/configuration-options/#mongodb-setting-storage.wiredTiger.engineConfig.cacheSizeGB).

The existing `MSSQL_MEMORY_LIMIT_MB`, `VALKEY_MAXMEMORY` and
`VALKEY72_MAXMEMORY` settings are also checked against their container limits.
Valkey's `k`/`m`/`g` units are decimal and `kb`/`mb`/`gb` are binary, with case
insensitive spelling; this differs from Docker's binary size suffixes. The
[Valkey configuration reference](https://github.com/valkey-io/valkey/blob/7.2/valkey.conf)
describes those units. Unlimited zero values and expressions are not part of
this bounded resource-setting contract.

Run the read-only check as the repository/private-file owner or in the authorized
root installation session:

```bash
python3 -B -I bootstrap/resource-tuning.py check
python3 -B -I bootstrap/resource-tuning.py check --engine mariaDb
```

Private files must remain mode `0600` or `0400`, with their original owner and a
single link. Public templates/option files may be `0644` or `0600`. The verifier
uses the existing checked file-descriptor reader, rejects links/aliases and
changed metadata, and never sources dotenv. Exported literal variables follow
Compose's precedence. Incomplete private limits are rejected rather than filled
from a newer public template. The output contains typed resource values and
static error codes; credentials and original dotenv contents are omitted.

The full dependency installer checks before storage registration, credential
generation and service changes. Each engine's start script checks before entering
the storage guard or calling Compose. Existing backups and diagnostic commands
retain their own execution path. MariaDB still calls the original image's official
entrypoint for initialization and user switching; the optional buffer argument is
added only for server commands. Non-server commands retain their arguments.

The check compares SQL Server's inner memory cap, PostgreSQL shared/maintenance
memory, MariaDB's buffer pool, MongoDB's cache and each Valkey cache with the
corresponding container limit. It does not reserve memory, budget all concurrent
queries/forks, establish whole-host admission or declare a host RAM minimum.
Container limits, private cache settings and actual workload evidence all remain
necessary. A lower-memory installation profile and its full-release integration
are separate work; parameter availability alone does not establish support.

The local contract suite covers actual private-file metadata, old and explicit
settings, rendered Compose and the MariaDB argv program with an owned final
executable stub. Compose serializes dollars as `$$`; an isolated, never-started
Docker container independently confirmed the runtime entrypoint uses single
dollars. The original mistaken serialized-program test failure is retained in
the QA evidence. These checks do not substitute for actual database initialization
or the root-only tests in a disposable VM; those must be recorded separately.
