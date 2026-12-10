#!/bin/bash
# 空闲自动关机：连续 IDLE_MINUTES 分钟没有生成活动，就关掉 AutoDL 省电费。
#
# 前提（2026-12-10 实测）：这台是「容器实例」，官方 API 不支持关机/开机，
# 只能用容器内 /usr/bin/shutdown（它 kill supervisord，平台随之回收实例）。
#
# 重要：关机后无法远程开机，必须人工去 AutoDL 控制台点开机。
# 想临时禁用：touch /srv/imggen/data/no_auto_shutdown
#
# 路径教训：本脚本原先把 /root/imggen 写死。应用迁到 /srv/imggen 后，
# 它读到的是那份不再更新的旧 jobs.json —— 永远“看起来空闲”，
# 于是会在用户排队途中把 GPU 关掉。所有路径必须指向 /srv/imggen。
#
# 用法：imggen-idle-shutdown.sh [--dry-run] [--force]
#   --dry-run  只打印判断结果，不关机
#   --force    跳过空闲判断，直接（安全）关机
set -u

DATA=/srv/imggen/data
JOBS=$DATA/jobs.json
FLAG_DISABLE=$DATA/no_auto_shutdown
LOG=/var/log/imggen-idle-shutdown.log
STATE=$DATA/.idle_since
IDLE_MINUTES=${IDLE_MINUTES:-30}
KEY=/root/.ssh/autodl_ed25519
PY=/srv/venv/bin/python
AD_HOST=connect.westc.seetacloud.com
AD_PORT=39085
SSH="ssh -i $KEY -p $AD_PORT -o StrictHostKeyChecking=no -o BatchMode=yes -o ConnectTimeout=20"
DRY=0
FORCE=0
for a in "$@"; do
  [ "$a" = "--dry-run" ] && DRY=1
  [ "$a" = "--force" ] && FORCE=1
done

log() { echo "[$(date '+%F %T')] $*" | tee -a "$LOG"; }

if [ -f "$FLAG_DISABLE" ]; then
  log "已禁用（存在 $FLAG_DISABLE），跳过"
  exit 0
fi

# 文件不存在时不能当成“空闲 0 分钟”也不要当成“空闲很久”：
# 读不到就退出，宁可多花电费，也不能误关。
if [ ! -f "$JOBS" ]; then
  log "找不到 $JOBS，为安全起见不关机"
  exit 0
fi

# ---- 1) 有没有正在跑/排队的任务 ----
ACTIVE=$($PY - "$JOBS" <<'PY' 2>/dev/null || echo "ERR"
import json, sys
try:
    d = json.load(open(sys.argv[1]))
except Exception:
    print("ERR"); raise SystemExit
n = sum(1 for v in d.values() if v.get("status") in ("queued", "running"))
print(n)
PY
)

if [ "$ACTIVE" = "ERR" ]; then
  log "读不到 jobs.json，为安全起见不关机"
  exit 0
fi
if [ "$ACTIVE" != "0" ]; then
  log "有 $ACTIVE 个任务在跑/排队，不关机"
  rm -f "$STATE"
  exit 0
fi

# ---- 2) 最后一次活动到现在多久 ----
IDLE=$(
$PY - "$JOBS" <<'PY' 2>/dev/null || echo "ERR"
import json, sys
from datetime import datetime
try:
    d = json.load(open(sys.argv[1]))
except Exception:
    print("ERR"); raise SystemExit
latest = None
for v in d.values():
    for k in ("finished_at", "started_at", "created"):
        t = v.get(k)
        if not t:
            continue
        try:
            dt = datetime.fromisoformat(t)
        except ValueError:
            continue
        if latest is None or dt > latest:
            latest = dt
if latest is None:
    print("ERR"); raise SystemExit
print(int((datetime.now() - latest).total_seconds() // 60))
PY
)

if [ "$FORCE" != "1" ]; then
  if [ "$IDLE" = "ERR" ]; then
    log "算不出空闲时长，为安全起见不关机"
    exit 0
  fi
  if [ "$IDLE" -lt "$IDLE_MINUTES" ]; then
    log "空闲 ${IDLE} 分钟 (< ${IDLE_MINUTES})，继续观察"
    exit 0
  fi
fi

# ---- 3) 关机前再确认：容器还活着吗 ----
if ! timeout 40 $SSH root@$AD_HOST 'true' >/dev/null 2>&1; then
  log "连不上容器，可能已经关机；不做操作"
  exit 0
fi

# ---- 4) 再查一次：远端有没有正在写结果的进程（防漏判）----
# 方括号技巧是必须的：用 ssh 执行 `pgrep -f 'qwen_pose_test|...'` 时，
# 远端实际是 bash -c "pgrep -f 'qwen_pose_test|...'"，这个 bash 自己的
# 命令行就含那些关键字，pgrep -f 匹配完整命令行会命中父 shell，
# 于是恒返回 ≥0 个假匹配，导致脚本永远以为有任务在跑、永远不关机
# （实测：原版 RUNNING=1，方括号版 RUNNING=0）。
# 写成 [q]wen_pose_test 后，字面量是 "[q]wen..."，正则才匹配 "qwen..."。
RUNNING=$(
  timeout 40 $SSH root@$AD_HOST \
    "pgrep -fc '[q]wen_pose_test|[r]un_pose_transfer|[r]un_wan_i2v' 2>/dev/null || echo 0" \
    2>/dev/null | tail -1
)
RUNNING=${RUNNING:-0}
case "$RUNNING" in
  ''|*[!0-9]*)
    log "远端进程检查返回异常值 '$RUNNING'，为安全起见不关机"
    exit 0
    ;;
esac
if [ "$RUNNING" -gt 0 ]; then
  log "远端仍有 $RUNNING 个生成进程，不关机"
  exit 0
fi

if [ "$DRY" = "1" ]; then
  log "[dry-run] 满足条件：空闲 ${IDLE:-?} 分钟、无任务、无远端生成进程 → 本应关机"
  exit 0
fi

# ---- 5) 执行关机 ----
log "空闲 ${IDLE:-?} 分钟，执行关机"
timeout 30 $SSH root@$AD_HOST '/usr/bin/shutdown' >/dev/null 2>&1
sleep 5
if timeout 15 $SSH root@$AD_HOST 'true' >/dev/null 2>&1; then
  log "关机命令已发出，但容器仍在响应（可能刚启动关机流程）"
else
  log "容器已停止响应，关机成功。需要时请到 AutoDL 控制台手动开机"
  rm -f "$STATE"
fi
