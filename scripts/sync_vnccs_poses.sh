#!/usr/bin/env bash
# 把 AutoDL 上的 VNCCS 姿势库（前端「动画库」）同步到本机 data/vnccs_poses。
#
# 姿势库现在常驻 VPS：浏览 / 缩略图 / 选取都不再依赖 GPU 在线。
# 只有在 GPU 上新增或更新了姿势后，才需要跑一次本脚本。
#
# 用法（在 VPS 上，root 或 imggen）：
#   /srv/imggen/scripts/sync_vnccs_poses.sh
#
# GPU 必须开机，且 /srv/imggen/data/autodl.json 里的 host/port 可用。
set -euo pipefail

APP_DIR="${APP_DIR:-/srv/imggen}"
DATA_DIR="${DATA_DIR:-$APP_DIR/data}"
LIB_DIR="${VNCCS_LOCAL_LIB:-$DATA_DIR/vnccs_poses}"
KEY="${SSH_KEY:-$APP_DIR/.ssh/autodl_ed25519}"
GPU_LIB="/root/ComfyUI/custom_nodes/ComfyUI_VNCCS_Utils/PoseLibrary"
PY="${PY:-/srv/venv/bin/python}"
[ -x "$PY" ] || PY="$(command -v python3)"

read -r HOST PORT < <("$PY" - <<PY
import json
cfg = json.load(open("$DATA_DIR/autodl.json", encoding="utf-8"))
print(cfg.get("host", ""), cfg.get("port", 0))
PY
)
if [ -z "${HOST:-}" ] || [ "${PORT:-0}" = "0" ]; then
  echo "autodl.json 里没有可用的 host/port" >&2
  exit 1
fi

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

echo "从 $HOST:$PORT 拉取姿势库…"
ssh -i "$KEY" -p "$PORT" -o ConnectTimeout=15 -o StrictHostKeyChecking=no \
  "root@$HOST" "tar -C '$(dirname "$GPU_LIB")' -czf - '$(basename "$GPU_LIB")'" \
  | tar -C "$STAGE" --strip-components=1 -xzf -

mkdir -p "$LIB_DIR"
rsync -a --delete "$STAGE"/ "$LIB_DIR"/
if id -u imggen >/dev/null 2>&1; then
  chown -R imggen:imggen "$LIB_DIR"
fi

echo "完成：$(find "$LIB_DIR" -name '*.webp' | wc -l) 个姿势 -> $LIB_DIR"
echo "服务端按 5 分钟缓存列表，想立刻生效：systemctl restart imggen"
