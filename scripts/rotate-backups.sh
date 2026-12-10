#!/usr/bin/env bash
# 备份轮转：只留最近 N 份 + 最早一份，避免 /root/imggen-backups 无限膨胀。
#
# 背景：截至 2026-12-10 该目录已有 43 个文件 / 12MB，文件名形如
# `app.py.bak-20261210-161646`，但早期还有 `app.py.bak-shard`、`app.py.bak-eta`
# 这种手工命名 —— 出问题时根本分不清哪份对应哪个版本。
#
# 本脚本把新备份统一命名为 `<文件>.<commit前7位>.<时间戳>`，
# 并且只清理「本脚本自己命名」的旧备份：手工命名的文件一律不动，
# 因为那是别人特意留下的，自动化没有资格判断它是否过期。
set -euo pipefail

BACKUP_DIR=/root/imggen-backups
KEEP_RECENT=5

mkdir -p "$BACKUP_DIR"

# 用法: rotate_backups.sh <文件名> [commit]
name="${1:?用法: rotate_backups.sh <文件名> [commit]}"
src="/srv/imggen/$name"
[ -f "$src" ] || { echo "源文件不存在: $src" >&2; exit 1; }

commit="${2:-}"
# 服务器上没有 git；优先用传入的 commit，其次用文件内容哈希前 7 位
# （哈希比时间戳有用：两份文件内容相同就一定同名，能直接看出“没变”）。
if [ -z "$commit" ]; then
  commit=$(git -C /root/imggen rev-parse --short=7 HEAD 2>/dev/null || true)
fi
if [ -z "$commit" ]; then
  commit=$(sha256sum "$src" | cut -c1-7)
fi
stamp=$(date +%Y%m%d-%H%M%S)
base=$(basename "$name")
dest="$BACKUP_DIR/$base.$commit.$stamp"
cp -a "$src" "$dest"
echo "已备份: $dest"

# 只匹配本脚本的命名格式：<base>.<7位十六进制>.<8位日期>-<6位时间>
esc="${base//./\\.}"
pattern="^${esc}\.[0-9a-f]{7}\.[0-9]{8}-[0-9]{6}$"

mapfile -t managed < <(
  find "$BACKUP_DIR" -maxdepth 1 -type f -printf '%f\n' \
    | grep -E "$pattern" | sort -r || true
)

count=${#managed[@]}
if [ "$count" -gt "$KEEP_RECENT" ]; then
  # 保留：最近 KEEP_RECENT 份 + 最早 1 份（最早的通常是“很久以前的已知可用版本”）
  oldest="${managed[$((count - 1))]}"
  for old in "${managed[@]:$KEEP_RECENT}"; do
    [ "$old" = "$oldest" ] && continue
    rm -f "$BACKUP_DIR/$old"
    echo "已清理: $old"
  done
fi

echo "--- 当前 ${base} 备份（共 $(find "$BACKUP_DIR" -maxdepth 1 -type f -name "$base*" | wc -l) 份）---"
find "$BACKUP_DIR" -maxdepth 1 -type f -name "$base*" -printf '  %f  %s bytes\n' | sort -r
