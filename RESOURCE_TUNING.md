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


## Native component acceptance (2026-12-13)

Exact code revision `e6bc3b0d9f3d73b6c20b145cc1f82ad9f03ae5b7` was tested
in a fresh headless Linux/amd64 VM with 4 vCPUs, 8192 MiB RAM and no virtual NIC.
The controller, QEMU and guest each exited zero; an independent verifier checked
134 source files and their Git modes, 23 immutable media files, the unchanged
base image and the final process identities. All 48 tests ran as guest root with
zero skipped, including early refusal before storage/credential changes and
ownership/data protection. Actual environment generation and overwrite refusal
also passed.

Actual pinned MariaDB, PostgreSQL and MongoDB images initialized successfully.
Each engine was recreated once (six distinct container IDs), retained its own
synthetic row and ran with an actual 1 GiB/2 CPU limit, no published ports and
network mode `none`. MariaDB used its unchanged 128 MiB option file before the
explicit 256 MiB override; official initialization and credentials worked.
PostgreSQL changed shared buffers from 256 to 128 MiB and retained the existing
12 MiB `work_mem` data setting. MongoDB changed its cache from 256 to 384 MiB.
Only the three owned final test containers were removed; synthetic data volumes
and the private test case were retained.

Two earlier complete attempts remain failures: local-package QA staging failed
before candidate execution, then an archive exported public files as mode 0664
and the reader correctly refused them (44 tests passed, four errors). The final
attempt fixed archive export/staging only, without relaxing file checks, changing
the candidate, raising timeouts or rewriting those failures. This is acceptance
of the engine/cache component only: SQL Server/Valkey whole-stack workload,
complete WhaleDeck installation, resource-profile integration, minimum RAM,
other platforms and physical-workstation acceptance remain separate gates.


## Fresh-install profile candidate

`bootstrap/install-dependencies.sh --resource-profile compact` selects a smaller
candidate template for a fresh instance. The equivalent non-interactive selector
is `DATABASE_PLATFORM_INSTALL_RESOURCE_PROFILE=compact`. Direct credential
creation also accepts `bootstrap/generate-env.sh --resource-profile compact`.
Omitting the selector retains the legacy template for a new instance, or the
recorded profile for an existing instance. A missing marker in an old private
file means `legacy`; existing private files are never converted to compact by
replaying an installer. A conflicting explicit selector or identity profile is
rejected before storage registration, credential generation or service changes.

| Component | Compact CPU ceiling | Compact memory ceiling | Internal setting |
| --- | --- | --- | --- |
| SQL Server | 2 | 3 GiB | 2048 MiB server cap |
| PostgreSQL | 2 | 1536 MiB | shared 256 MiB, maintenance 64 MiB, planner hint 1 GiB, 100 connections |
| MariaDB | 2 | 1 GiB | explicit buffer pool 256 MiB, option file unchanged |
| MongoDB | 2 | 1 GiB | WiredTiger 0.25 GiB |
| Valkey | 2 | 512 MiB | maxmemory 128 MiB |
| Valkey 7.2 | 2 | 384 MiB | maxmemory 96 MiB |
| Authentik server / worker, each | 2 | 1536 MiB | original authentication settings retained |

The fresh private root and identity files record
`DATABASE_PLATFORM_RESOURCE_PROFILE=compact`. Profile selection renders only
public placeholders before credentials exist. It does not print private files,
modify the MariaDB option file or force PostgreSQL `work_mem`. Conflicting
exported compact values are refused at the dependency installer preflight.
Private resource values remain configurable after installation: the marker is
provenance, not enforcement of the original numeric template on later starts.

This table is a configuration candidate. It establishes neither a supported
host RAM minimum nor complete WhaleDeck support. Whole-release preflight,
WhaleDeck gateway/API/Worker limits, first installation, replay, reboot, actual
application business and the original physical workstation require their own
exact-version acceptance. The earlier three-engine acceptance tested e6bc3b0;
it does not automatically accept this later profile entrypoint change.


The exact later profile candidate `dd2c5051a389a2dafd657f30e6e8d71a15cb3ae6`
also completed a new clean no-VNIC 4-vCPU/8-GiB component run. All 61 tests ran
as guest root with zero skipped, including actual compact credential generation,
profile/export conflict refusal before mutations and identity conflict refusal
before storage/database calls. The original three-engine custom-case runtime
was rerun on this exact revision: six actual container IDs, data/configuration
retention, no published ports and normal shutdown all passed. Its controller,
QEMU, guest and independent verifier exited zero; 136 source files with exact Git
modes, 23 media files and the base image were unchanged. The engine runtime
uses its documented per-engine custom case, not the entire compact profile:
this does not establish simultaneous six-engine/Authentik compact capacity,
WhaleDeck full-release integration, a host minimum or physical acceptance.

## MongoDB health checks on a busy host

If a health check times out, Docker stops the process it launched. The
Compose command now runs `exec mongosh` so the shell gives its process
slot to the probe. Repeated timeouts previously left several probes
running in the same memory budget as the database.

On 2026-12-16, two isolated containers used the release MongoDB image
`sha256:52ba5332636758f2375228827d5cf7460e25c02063ba19c243e5d262cf4e7924`.
Each had two CPUs, 1 GiB of memory and no network. With a deliberately
slow `mongosh --nodb` command, a 10-second interval and an 8-second
timeout, the old command left one, two and three live processes after
three successive timeouts. The revised command left zero after each.
A separate database started with authentication and a 0.25 GiB
WiredTiger cache. Its configured ping returned exit code 0 three times
in succession. The installer still needs a full run with this change.
