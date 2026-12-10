#!/usr/bin/env bash
set -Eeuo pipefail

APP_DIR="${MAPLE_APP_DIR:-/opt/maple/app}"
CONTAINER_NAME="${MAPLE_CONTAINER_NAME:-tencent-app-1}"
COS_DESTINATION="${MAPLE_COS_DESTINATION:-}"
if [[ -z "${COS_DESTINATION}" ]]; then
  echo "请设置 MAPLE_COS_DESTINATION，例如 cos://maple-backup/data/" >&2
  exit 1
fi
if ! command -v coscli >/dev/null 2>&1; then
  echo "未找到 coscli，请先按腾讯云 COSCLI 文档安装并配置最小权限密钥。" >&2
  exit 1
fi

cd "${APP_DIR}/deploy/tencent"
BACKUP_DIR="$(mktemp -d /tmp/maple-backup.XXXXXX)"
trap 'rm -rf -- "${BACKUP_DIR}"' EXIT
docker exec -i "${CONTAINER_NAME}" python - <<'PY' > "${BACKUP_DIR}/platform.db"
import os, sqlite3, sys, tempfile
from contextlib import closing
fd, backup_path = tempfile.mkstemp(suffix='.db')
os.close(fd)
try:
    with closing(sqlite3.connect('/app/data/platform.db')) as source, closing(sqlite3.connect(backup_path)) as target:
        source.backup(target)
    with open(backup_path, 'rb') as stream:
        sys.stdout.buffer.write(stream.read())
finally:
    if os.path.exists(backup_path):
        os.unlink(backup_path)
PY
docker cp "${CONTAINER_NAME}:/app/data/uploads" "${BACKUP_DIR}/uploads"
for entry in account-encryption.key knowledge; do
  if docker exec "${CONTAINER_NAME}" test -e "/app/data/${entry}"; then
    docker cp "${CONTAINER_NAME}:/app/data/${entry}" "${BACKUP_DIR}/${entry}"
  fi
done
coscli sync "${BACKUP_DIR}/" "${COS_DESTINATION}" -r --snapshot-path=/var/lib/maple-cos-snapshot
echo "COS 备份完成：${COS_DESTINATION}"
