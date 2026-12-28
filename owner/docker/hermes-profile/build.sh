#!/bin/bash
# 在 node010 上构建 hermes-profile:latest 镜像（自动备份旧镜像并注入宿主机编译好的 libsqlite3.so.3.53.4）
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SQLITE_SO="${SQLITE_SO_PATH:-/data/hermes/sqlite-fixed/output/lib/libsqlite3.so.3.53.4}"
IMAGE_NAME="${IMAGE_NAME:-hermes-profile:latest}"
BACKUP_TAG="hermes-profile:bak-$(date +%Y%m%d-%H%M%S)"

if [ ! -f "$SQLITE_SO" ]; then
    echo "[build] ERROR: missing $SQLITE_SO" >&2
    exit 1
fi

if docker image inspect "$IMAGE_NAME" >/dev/null 2>&1; then
    docker tag "$IMAGE_NAME" "$BACKUP_TAG"
    echo "[build] Tagged existing $IMAGE_NAME -> $BACKUP_TAG"
fi

BUILD_CTX="$(mktemp -d /tmp/hermes-profile-build.XXXXXX)"
trap 'rm -rf "$BUILD_CTX"' EXIT

cp "$SCRIPT_DIR/Dockerfile" "$BUILD_CTX/Dockerfile"
cp "$SCRIPT_DIR/entrypoint-fleet.sh" "$BUILD_CTX/entrypoint-fleet.sh"
cp "$SCRIPT_DIR/90-westcloud-inspect.conf" "$BUILD_CTX/90-westcloud-inspect.conf"
cp "$SQLITE_SO" "$BUILD_CTX/libsqlite3.so.3.53.4"
chmod +x "$BUILD_CTX/entrypoint-fleet.sh"

echo "[build] Building $IMAGE_NAME from $BUILD_CTX ..."
docker build -t "$IMAGE_NAME" "$BUILD_CTX"
echo "[build] Successfully built $IMAGE_NAME (rollback tag: $BACKUP_TAG)"
