#!/usr/bin/env bash
set -euo pipefail

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
[[ ${DATABASE_PLATFORM_DISPOSABLE_QA:-0} == 1 && $(systemd-detect-virt --vm) != none ]] || {
  echo 'Backup/restore validation requires an explicitly disposable VM instance.' >&2
  exit 2
}
set -a
# shellcheck disable=SC1091
. "$repo_root/.images.env"
# shellcheck disable=SC1091
. "$repo_root/.env"
set +a
stamp=$(date +%Y%m%d_%H%M%S)
database="dbp_restore_${stamp}_$(openssl rand -hex 4)"

sql_query() {
  local query=$1
  docker exec database-platform-sqlserver bash -ec '
    tool=$(command -v sqlcmd || true)
    [[ -n "$tool" ]] || tool=/opt/mssql-tools18/bin/sqlcmd
    "$tool" -C -S localhost -U sa -P "$MSSQL_SA_PASSWORD" -b -h -1 -W -Q "$1"
  ' _ "$query"
}

pg_query() {
  docker exec -e PGPASSWORD="$POSTGRES_PASSWORD" database-platform-postgres \
    psql -h 127.0.0.1 -U postgres -d "$1" -Atqc "$2"
}

maria_query() {
  docker exec database-platform-mariadb mariadb -uroot -p"$MARIADB_ROOT_PASSWORD" -Nse "$1"
}

mongo_eval() {
  docker exec database-platform-mongodb mongosh --quiet \
    --username "$MONGODB_ROOT_USERNAME" --password "$MONGODB_ROOT_PASSWORD" \
    --authenticationDatabase admin --eval "$1"
}

cleanup() {
  (
    set +e
    sql_query "IF DB_ID(N'${database}') IS NOT NULL BEGIN ALTER DATABASE [${database}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE; DROP DATABASE [${database}]; END" >/dev/null 2>&1
    docker exec -e PGPASSWORD="$POSTGRES_PASSWORD" database-platform-postgres dropdb -h 127.0.0.1 -U postgres --if-exists ${database} >/dev/null 2>&1
    maria_query "DROP DATABASE IF EXISTS ${database};" >/dev/null 2>&1
    mongo_eval "db.getSiblingDB('${database}').dropDatabase()" >/dev/null 2>&1
    docker exec database-platform-valkey valkey-cli --no-auth-warning -a "$VALKEY_PASSWORD" DEL dbp:restore:${database} >/dev/null 2>&1
    docker rm -f "dbp-valkey-probe-${database}" >/dev/null 2>&1
  )
}
trap cleanup EXIT
cleanup

echo 'Testing SQL Server backup and restore...'
sql_query "CREATE DATABASE [${database}];" >/dev/null
sql_query "CREATE TABLE [${database}].dbo.probe (value int NOT NULL); INSERT INTO [${database}].dbo.probe VALUES (42);" >/dev/null
"$repo_root/sqlServer/scripts/backup.sh" >/dev/null
sql_id=$(sql_query "SET NOCOUNT ON; SELECT DB_ID(N'${database}');" | tr -d '[:space:]')
[[ $sql_id =~ ^[0-9]+$ ]]
sql_backups=("$HDD_DATA_ROOT"/sqlServer/backup/db_${sql_id}_*.bak)
sql_backup=${sql_backups[-1]}
sql_query "ALTER DATABASE [${database}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE; DROP DATABASE [${database}];" >/dev/null
"$repo_root/sqlServer/scripts/restore.sh" "$sql_backup" ${database} --confirm >/dev/null
[[ $(sql_query "SET NOCOUNT ON; SELECT value FROM [${database}].dbo.probe;" | tr -d '[:space:]') == 42 ]]

echo 'Testing PostgreSQL backup and isolated restore...'
docker exec -e PGPASSWORD="$POSTGRES_PASSWORD" database-platform-postgres createdb -h 127.0.0.1 -U postgres ${database}
pg_query ${database} "CREATE TABLE probe(value integer NOT NULL); INSERT INTO probe VALUES (42);"
"$repo_root/postgres/scripts/backup.sh" >/dev/null
pg_backups=("$HDD_DATA_ROOT"/postgres/backup/db_${database}_*.dump)
pg_backup=${pg_backups[-1]}
docker exec -e PGPASSWORD="$POSTGRES_PASSWORD" database-platform-postgres dropdb -h 127.0.0.1 -U postgres ${database}
"$repo_root/postgres/scripts/restore.sh" "$pg_backup" ${database} --confirm >/dev/null
[[ $(pg_query ${database} 'SELECT value FROM probe;') == 42 ]]

echo 'Testing MariaDB backup and restore...'
maria_query "CREATE DATABASE ${database}; CREATE TABLE ${database}.probe(value INT NOT NULL); INSERT INTO ${database}.probe VALUES (42);"
"$repo_root/mariaDb/scripts/backup.sh" >/dev/null
maria_backups=("$HDD_DATA_ROOT"/mariaDb/backup/mariadb_all_*.sql.gz)
maria_backup=${maria_backups[-1]}
maria_query "DROP DATABASE ${database};"
"$repo_root/mariaDb/scripts/restore.sh" "$maria_backup" --confirm >/dev/null
[[ $(maria_query "SELECT value FROM ${database}.probe;") == 42 ]]

echo 'Testing MongoDB backup and isolated restore...'
mongo_eval "db.getSiblingDB('${database}').probe.insertOne({value: 42})" >/dev/null
"$repo_root/mongoDb/scripts/backup.sh" >/dev/null
mongo_backups=("$HDD_DATA_ROOT"/mongoDb/backup/mongodb_all_*.archive.gz)
mongo_backup=${mongo_backups[-1]}
mongo_eval "db.getSiblingDB('${database}').dropDatabase()" >/dev/null
"$repo_root/mongoDb/scripts/restore.sh" "$mongo_backup" --confirm >/dev/null
[[ $(mongo_eval "db.getSiblingDB('${database}').probe.findOne().value") == 42 ]]

echo 'Testing Valkey snapshot in an isolated container...'
docker exec database-platform-valkey valkey-cli --no-auth-warning -a "$VALKEY_PASSWORD" SET dbp:restore:${database} 42 >/dev/null
"$repo_root/valkey/scripts/backup.sh" >/dev/null
valkey_backups=("$HDD_DATA_ROOT"/valkey/backup/valkey_*.rdb)
valkey_backup=${valkey_backups[-1]}
docker run --pull never --rm -d --name "dbp-valkey-probe-${database}" \
  --entrypoint valkey-server \
  -v "$valkey_backup:/data/dump.rdb:ro" \
  "$VALKEY_IMAGE" --appendonly no --save '' --protected-mode no >/dev/null
for _ in {1..20}; do
  if docker exec dbp-valkey-probe-${database} valkey-cli ping >/dev/null 2>&1; then break; fi
  sleep 1
done
[[ $(docker exec dbp-valkey-probe-${database} valkey-cli GET dbp:restore:${database}) == 42 ]]

echo 'Testing production Valkey restore path...'
docker exec database-platform-valkey valkey-cli --no-auth-warning -a "$VALKEY_PASSWORD" SET "dbp:restore:${database}" 314 >/dev/null
"$repo_root/valkey/scripts/restore.sh" "$valkey_backup" --confirm >/dev/null
[[ $(docker exec database-platform-valkey valkey-cli --no-auth-warning -a "$VALKEY_PASSWORD" GET "dbp:restore:${database}") == 42 ]]

echo 'Testing Valkey 7.2 backup and restore...'
docker exec database-platform-valkey72 valkey-cli --no-auth-warning -a "$VALKEY72_PASSWORD" SET "dbp:restore:${database}" 42 >/dev/null
"$repo_root/valkey72/scripts/backup.sh" >/dev/null
valkey72_backups=("$HDD_DATA_ROOT"/valkey72/backup/valkey72_*.rdb)
valkey72_backup=${valkey72_backups[-1]}
docker exec database-platform-valkey72 valkey-cli --no-auth-warning -a "$VALKEY72_PASSWORD" SET "dbp:restore:${database}" 314 >/dev/null
"$repo_root/valkey72/scripts/restore.sh" "$valkey72_backup" --confirm >/dev/null
[[ $(docker exec database-platform-valkey72 valkey-cli --no-auth-warning -a "$VALKEY72_PASSWORD" GET "dbp:restore:${database}") == 42 ]]
docker exec database-platform-valkey72 valkey-cli --no-auth-warning -a "$VALKEY72_PASSWORD" DEL "dbp:restore:${database}" >/dev/null
for engine in postgres mariaDb mongoDb sqlServer valkey valkey72; do
  "$repo_root/$engine/scripts/verify-backup.sh" >/dev/null
  "$repo_root/scripts/backup-metadata.sh" "$engine" | jq -e '.totalSizeBytes > 0 and (.files | length) > 0' >/dev/null
done
echo 'All six database backup/restore validation scenarios passed.'
