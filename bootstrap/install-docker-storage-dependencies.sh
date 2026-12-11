#!/usr/bin/env bash
set -Eeuo pipefail

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
[[ $repo_root =~ ^/[A-Za-z0-9_./-]+$ ]] || { echo 'Unsupported repository path for systemd storage dependencies.' >&2; exit 1; }
source "$repo_root/scripts/storage.sh"

configuration() {
  printf '%s\n' '# Managed by database-platform: do not start Docker before its bind-mount storage.' \
    '[Unit]' "RequiresMountsFor=$repo_root $NVME_DATA_ROOT $HDD_DATA_ROOT" \
    '[Service]' 'ExecStartPre=/usr/bin/python3 -B -I /usr/local/libexec/database-platform-storage-layout.py check'
}
case ${1:-install} in
  --print) [[ $# -eq 1 ]] || exit 2; read_storage_settings generation; configuration; exit 0 ;;
  install) [[ $# -le 1 ]] || exit 2 ;;
  *) echo 'Usage: install-docker-storage-dependencies.sh [install|--print]' >&2; exit 2 ;;
esac
[[ $EUID -eq 0 ]] || { echo 'Run with sudo.' >&2; exit 1; }
read_storage_settings
command -v systemctl >/dev/null
# Only the immutable, root-controlled copy executes during Docker startup.
# The checkout remains owned by its operator and is never a boot-time program.
library=/usr/local/libexec
[[ -d $library && ! -L $library && $(stat -c %u "$library") == 0 ]] || {
  [[ ! -e $library && ! -L $library ]] || exit 2
  install -d -o root -g root -m 0755 "$library"
}
[[ $(stat -c %a "$library") =~ ^(755|750|700)$ ]] || exit 2
helper="$library/database-platform-storage-layout.py"
[[ ! -L $helper && ( ! -e $helper || ( -f $helper && $(stat -c '%u:%h' "$helper") == 0:1 ) ) ]] || exit 2
helper_temporary=$(mktemp "$library/.database-platform-storage.XXXXXXXX")
trap 'rm -f -- "$helper_temporary"' EXIT
install -o root -g root -m 0755 "$repo_root/bootstrap/storage-layout.py" "$helper_temporary"
mv -T -- "$helper_temporary" "$helper"
dropin_dir=/etc/systemd/system/docker.service.d
target="$dropin_dir/database-platform-storage.conf"
[[ ! -L $dropin_dir && ! -L $target ]] || { echo 'Refusing a symlinked systemd drop-in.' >&2; exit 1; }
if [[ -e $dropin_dir ]]; then
  [[ -d $dropin_dir && $(stat -c %u "$dropin_dir") == 0 && $(stat -c %a "$dropin_dir") =~ ^(755|750|700)$ ]] || exit 2
else
  install -d -o root -g root -m 0755 "$dropin_dir"
fi
if [[ -e $target ]]; then
  [[ -f $target && $(stat -c '%u:%h' "$target") == 0:1 ]] || { echo 'Existing storage drop-in is not a root-owned regular file.' >&2; exit 1; }
  grep -qFx '# Managed by database-platform: do not start Docker before its bind-mount storage.' "$target" || {
    echo 'Existing storage drop-in is not managed by this installer; inspect it manually.' >&2
    exit 1
  }
fi
temporary=$(mktemp "$dropin_dir/.database-platform-storage.XXXXXX")
trap 'rm -f -- "$temporary"' EXIT
configuration > "$temporary"
chmod 0644 "$temporary"
chown root:root "$temporary"
if ! cmp -s "$temporary" "$target"; then mv -T -- "$temporary" "$target"; fi
systemctl daemon-reload
echo 'Pinned Docker storage dependencies installed. Docker was not restarted.'
