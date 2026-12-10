#!/bin/sh
# 历史数据保留：每周跑一次，超过 90 天的任务连同图片一起清理。
#
# 默认就带 --apply：90 天是足够长的窗口，真到那时删除是预期行为。
# 但先 dry-run 一次并留痕，便于事后追查删了什么。
#
# 注意：prune_history.py 自己会跳过 queued/running 的任务，
# 也会在文件删失败时保留记录，避免出现"记录在、图没了"。
set -eu
APP=/srv/imggen
DAYS=${PRUNE_DAYS:-90}
LOG=/var/log/imggen-prune.log

cd "$APP" || exit 1

echo "=== $(date '+%F %T') dry-run 预览 ===" >> "$LOG"
python3 scripts/prune_history.py --days "$DAYS" >> "$LOG" 2>&1 || true

echo "=== $(date '+%F %T') 执行清理 ===" >> "$LOG"
python3 scripts/prune_history.py --days "$DAYS" --apply >> "$LOG" 2>&1 || true

echo "=== $(date '+%F %T') 完成 ===" >> "$LOG"
