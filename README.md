# Database Platform

This repository deploys six independent database/cache stacks and the internal Authentik identity stack on the remote workstation:

| Stack | Version | Container endpoint | NVMe runtime data | HDD backup |
| --- | --- | --- | --- | --- |
| SQL Server | 2025 CU9 | `sqlserver:1433` on `database-platform-db-sqlserver` | `/dataNvme/DockerData/sqlServer` | `/data/DockerData/sqlServer/backup` |
| PostgreSQL | 18.6 | `postgres:5432` on `database-platform-db-postgres` | `/dataNvme/DockerData/postgres` | `/data/DockerData/postgres/backup` |
| MariaDB | 11.8.9 LTS | `mariadb:3306` on `database-platform-db-mariadb` | `/dataNvme/DockerData/mariaDb` | `/data/DockerData/mariaDb/backup` |
| MongoDB | 7.0.41 | `mongodb:27017` on `database-platform-db-mongodb` | `/dataNvme/DockerData/mongoDb` | `/data/DockerData/mongoDb/backup` |
| Valkey | 9.1.2 | `valkey:6379` on `database-platform-cache-general` | `/dataNvme/DockerData/valkey` | `/data/DockerData/valkey/backup` |
| Valkey compatibility | 7.2.14 | `valkey72:6379` on `database-platform-cache-valkey72` | `/dataNvme/DockerData/valkey72` | `/data/DockerData/valkey72/backup` |

All image references are centralized in the repository-root `.images.env` and include an immutable digest. SQL Server uses the workstation's existing MCR accelerator while retaining Microsoft's original manifest digest; Docker Official Images use the daemon's configured Docker Hub mirror. The root `.env` contains database/cache runtime settings and secrets, while `authentik/.env` contains all Authentik runtime settings and its dedicated PostgreSQL credentials. Real environment files are ignored by Git. Each stack has its own network, health check, resource limit, start/stop/check/backup/restore scripts, and explicit bind mounts. No anonymous volume contains production data. Valkey 9 remains the default general-purpose instance; Valkey 7.2 is an isolated compatibility instance for applications whose supported matrix has not reached the current major release.

`bootstrap/bootstrap-whaledeck.sh` idempotently creates the least-privilege `whaledeck` PostgreSQL role/database and the Valkey 9 `whaledeck` ACL user. Generated credentials remain only in the root private `.env` (mode `0600`); the cache identity is restricted to `whaledeck:*` keys and cannot call configuration, ACL, or shutdown commands.

The cache ACL explicitly grants `TIME` for the BFF session Lua scripts. Read/write/connection/scripting categories alone do not include this command on Valkey 9. `validation/check-whaledeck-credentials.sh` checks this permission and the session hash/TTL commands alongside denial of configuration, ACL, shutdown, flush and foreign-key access; no application data is written by that validation.

Authentik 2026.8.3 reuses PostgreSQL 18.6 with a dedicated database and least-privilege role. Its HTTP endpoint is available only as `http://authentik:9000` on the internal `database-platform-app-authentik` network. The unused TLS listener is restricted to container loopback, and no host port is published. The future Dashboard/reverse proxy can join this network without gaining access to the PostgreSQL network.

## Environment files

Engine cache settings and read-only cache/container limit checks are described in
[Resource tuning](RESOURCE_TUNING.md). Existing private settings and MariaDB option
files are preserved; configurable cache values do not establish a minimum host
memory requirement or replace complete-release runtime acceptance.

| File | Responsibility |
| --- | --- |
| `/.images.env` | Every deployed container image tag and immutable digest, including Authentik |
| `/.env` | Shared paths plus database/cache credentials and resource limits |
| `/authentik/.env` | Authentik secret, storage/resource settings, and its dedicated PostgreSQL credentials |

Do not put image variables in either runtime `.env`. Compose wrappers always load `.images.env` first and the relevant runtime file second.
`scripts/check-env-layout.sh` enforces this separation and rejects the retired root `.authentik.env` layout.

Container output uses Docker's `local` logging driver with five 20 MiB segments per container and compression. SQL Server error logs are cycled daily, MariaDB slow/general logs are off by default, MariaDB binlogs expire after three days, and `check-all.sh` fails when either storage tier reaches 85% usage.

## Important license note

The example uses `MSSQL_PID=Developer`, which is licensed only for development and testing. This workstation's private `.env` contains the supplied enterprise product key, and the running instance has been verified as Enterprise Edition; the key is not stored in Git or documentation.

## Operations

For installation or resuming a partially completed installation, run `sudo ./bootstrap/install-dependencies.sh`. It preserves private environment files, creates missing Whale Deck credentials, checks for foreign containers holding the same data mounts, then starts every dependency. Legacy migrations remain an explicit separate workflow. The Whale Deck repository's `install.sh` calls this entry point after checking packages and Docker.

The installer also adds a root-owned Docker systemd drop-in with `RequiresMountsFor` for this configuration checkout, NVMe runtime data and HDD backups. It refuses an unavailable `/data` HDD mount and does not restart Docker. Existing hosts can run `sudo bash ./bootstrap/install-docker-storage-dependencies.sh` separately; `--print` displays only the non-secret generated unit configuration. This prevents Docker from starting before its bind-mount storage on a subsequent boot. MariaDB's configuration-file bind additionally uses `create_host_path: false`, so a missing file is rejected rather than replaced with an empty directory. A verified dependency graph is not proof of a completed reboot drill.

Run commands from any directory:

```bash
/data/GitRepos/database-platform/scripts/check-all.sh
/data/GitRepos/database-platform/postgres/scripts/backup.sh
/data/GitRepos/database-platform/sqlServer/scripts/restore.sh /data/DockerData/sqlServer/backup/example.bak restored_database
```

Daily logical backups are installed in the `user` crontab. Local HDD backups are a recovery copy, not a disaster-recovery copy; add encrypted off-host replication before treating the service as production-ready.

The workstation installs normal operating-system package upgrades every Sunday at 20:00 through `database-platform-workstation-update.timer`. The job is persistent (a missed run executes after the next boot), writes to the bounded system journal, and never reboots the workstation automatically. Inspect it with:

```bash
systemctl list-timers database-platform-workstation-update.timer
journalctl -u database-platform-workstation-update.service
```

### One-time migration from legacy `dcfs*` runtime names

The migration keeps the old containers stopped for rollback and reuses the existing bind-mounted data. It never runs old and new database containers against the same data directory at the same time.

```bash
./scripts/migrate-from-dcfs.sh
sudo ./bootstrap/install-workstation-update-systemd.sh
./scripts/check-all.sh
```

If validation fails, run `./scripts/rollback-to-dcfs.sh`. Only after Whale Deck acceptance, remove the stopped legacy container objects with `./scripts/finalize-dcfs-migration.sh --confirm`; bind-mounted NVMe/HDD data is not removed.

## Network boundary

Database ports are not published to the workstation. Every database network is marked `internal`, and only application containers explicitly attached to the matching network can connect. Do not add host port mappings for convenience.

Authentik follows the same boundary: no host port is published. Its dedicated application network is also internal, ready for a future unified Dashboard/reverse proxy.

## Candidate configurable storage layout

The portable-storage branch adds one root-owned registration at
`/etc/database-platform/storage-layout.json`. It records the canonical checkout,
the runtime and persistent/backup namespaces, filesystem UUIDs and mount points,
the namespace and fixed database directory inodes, and a one-way identity
initialization marker. Environment variables cannot select an
alternative registration. `.env` keeps the compatible `NVME_DATA_ROOT` and
`HDD_DATA_ROOT` keys; their values must match the registration. The HDD-named
namespace also contains Authentik's persistent files, as in the legacy layout.

For a fresh instance, choose canonical, disjoint absolute directories. Install
on an already mounted ext4 or XFS filesystem; this installer does not partition,
format or mount disks. The following example explicitly selects local retention
on a normal single-filesystem host:

```bash
sudo bash bootstrap/install-dependencies.sh \
  --runtime-root /srv/database-platform-data/runtime \
  --backup-root /srv/database-platform-data/persistent \
  --storage-mode local-retention
```

The default `separate-filesystems` mode keeps the old layout's requirement for
distinct filesystem UUIDs. Non-root mounts must have persistent fstab/systemd
mount units. Separate filesystems are not evidence of independent physical
backup devices. `local-retention` describes local history and recovery, without
claiming protection against a disk failure. The full WhaleDeck storage policy,
release and physical-device acceptance still require their own integration.

A pre-existing private environment without a registration requires an explicit
administrator initialization with `--initialize-existing`; ordinary reruns do
not silently adopt a missing registration. Existing registrations refuse changes
to paths, mode, repository or device identity. Relocation and device replacement
are separate migration operations. Planning and standalone environment generation
also reject an existing conflicting Authentik namespace before filesystem
discovery, configuration publication, credential creation or service startup. Do not remove a registration to change it.

Generate the private cluster environment before directory preparation; the CLI
refuses preparation without it. Directory preparation pins the namespace inodes
before services can use them.
Rerunning installation preserves existing credentials and data; missing or
replaced registered namespaces are refused instead of recreated as empty data.
Prepared registrations also pin the 31 fixed stack/backup directories. A missing
or replaced data directory refuses replay instead of becoming an empty database.
After preparation, losing the private cluster environment never authorizes new
credentials. Once Authentik is initialized, a missing private identity file also
refuses setup; existing identity data blocks regeneration before that marker is
committed. Restore the private files rather than generating replacements.
Credential generation holds an inherited checkout-directory lock across the
existence checks and file creation, so concurrent first-run generators cannot
overwrite each other's credentials. A partial environment pair is preserved and
refused on rerun.
Only newly created ancestors receive traversal permissions. SQL Server's fixed
data/log/backup directories retain the established UID 10001/GID 0 policy;
pre-existing data files are never recursively chowned.

Compose binds use `create_host_path: false`. Docker's root-owned startup helper
checks the registration before the daemon starts; the checkout is not executed
as a boot precondition. Backup and restore host I/O uses validated inherited
directory descriptors, while Docker bind sources remain registered logical paths
with automatic directory creation disabled. The Valkey restore helper verifies
both bound directory identities and the anchored archive digest before writing;
procfs descriptor paths are never passed to runc as bind sources. The restored
RDB is loaded in a bounded socket-only helper and converted into a verified AOF
before the production AOF-enabled service starts. A healthy container alone is
not proof that the snapshot data was restored. The converter retains native RDB
base files, checks the bounded generated manifest, validates the base with
`valkey-check-rdb` and incremental files with `valkey-check-aof`. This handles
the pinned Valkey 9 checker's Redis-only RDB-header dispatch while preserving
native snapshot types. The conversion follows the [Valkey persistence
procedure](https://valkey.io/topics/persistence/#how-i-can-switch-to-aof-if-im-currently-using-dumprdb-snapshots).
Stack stop scripts use fixed local container names and Compose project labels,
so they remain usable when storage or private files fail. Stop keeps the stopped
container; `start.sh` starts it again through Compose. Legacy DCFS migration tools
remain limited to the original registered storage layout.

`python3 -B -W error::ResourceWarning -m unittest discover -s tests -p test_storage_layout.py` exercises private fixture boundaries; the root-specific
cases require an isolated Linux root environment. The destructive backup/restore
validation is restricted to an explicitly disposable VM with
`DATABASE_PLATFORM_DISPOSABLE_QA=1` and generates unique probe databases. New
storage support remains a candidate until the actual deployment, replay and
reboot matrices have passed; a parsed configuration is not runtime acceptance.

The database component's two clean no-VNIC layout runs have now completed at
`94ca53e`; see the [native component evidence](docs/qa/PORTABLE_STORAGE_LAYOUT.md)
for the exact source, hardware, original failures and whole-release exclusions.
The subsequent example defaults use the official Microsoft and Authentik
registries with the same immutable digests. [Anonymous upstream manifest
verification](docs/qa/CANONICAL_IMAGE_DEFAULTS.md) records that limited check;
existing private image settings are preserved. A new host's complete online
image transfer and the final WhaleDeck release still need their own acceptance.
