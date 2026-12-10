#!/bin/bash
# 部署后检查：有没有残留指向 /root/imggen 的引用。
#
# 为什么需要：2026-12-10 迁移到 /srv/imggen 时，两个 cron 脚本写死了旧路径：
#   - imggen-maint.sh（每日备份）→ 一直在备份那份不再更新的旧库
#   - imggen-idle-shutdown.sh（空闲关机）→ 读旧 jobs.json，会在排队时关掉 GPU
# 两个 bug 都是同一原因，且都不会报错，属于"安静地错"。
# 这个脚本把同类问题变成一次可见的检查。
#
# 用法：imggen-check-paths.sh          只看
#       imggen-check-paths.sh --strict  有残留就退出码 1（适合放进部署脚本）
set -u

STRICT=0
[ "${1:-}" = "--strict" ] && STRICT=1

# 真正要抓的只有"应用目录"：/root/imggen 后面不跟 -backups。
PATTERN='/root/imggen([^-]|$)'
SELF=imggen-check-paths.sh
HITS=0

echo "=== 扫描可执行脚本与单元（排除注释行与本脚本）==="
for dir in /usr/local/bin /etc/systemd/system /etc/cron.d; do
  [ -d "$dir" ] || continue
  while IFS= read -r line; do
    [ -z "$line" ] && continue
    file=${line%%:*}
    [ "$(basename "$file")" = "$SELF" ] && continue
    body=${line#*:*:}
    # 跳过纯注释行
    trimmed=$(printf '%s' "$body" | sed 's/^[[:space:]]*//')
    case "$trimmed" in
      \#*) continue ;;
    esac
    echo "  $line"
    HITS=$((HITS + 1))
  done < <(grep -rnE "$PATTERN" "$dir" 2>/dev/null || true)
done

echo
echo "=== 扫描 crontab ==="
while IFS= read -r line; do
  [ -z "$line" ] && continue
  echo "  $line"
  HITS=$((HITS + 1))
done < <(crontab -l 2>/dev/null | grep -E "$PATTERN" | grep -vE '^[[:space:]]*#' || true)

echo
echo "=== 应用目录自身 ==="
if [ -d /root/imggen ]; then
  echo "  WARN /root/imggen 仍存在"
  HITS=$((HITS + 1))
else
  echo "  OK /root/imggen 已不存在"
fi

echo
echo "=== 备份目录（应当存在，不算残留） ==="
if [ -d /root/imggen-backups ]; then
  echo "  OK /root/imggen-backups，$(ls /root/imggen-backups | wc -l) 个文件"
else
  echo "  WARN 备份目录不存在"
fi

echo
echo "=== 关键路径存在性 ==="
MISSING=0
for p in /srv/imggen/app.py /srv/imggen/user_system.py /srv/venv/bin/gunicorn \
         /srv/imggen/data/app.db /srv/imggen/.env /srv/imggen/.ssh/autodl_ed25519; do
  if [ -e "$p" ]; then
    echo "  OK   $p"
  else
    echo "  FAIL 缺失 $p"
    MISSING=$((MISSING + 1))
  fi
done

echo
echo "=== 脚本可执行位 ==="
for f in imggen-maint.sh imggen-idle-shutdown.sh imggen-backup.sh \
         imggen-prune.sh imggen-selfcheck.sh imggen-check-paths.sh; do
  p="/usr/local/bin/$f"
  if [ -x "$p" ]; then
    echo "  OK   $f"
  else
    echo "  FAIL $f 不可执行或缺失"
    MISSING=$((MISSING + 1))
  fi
done

echo
TOTAL=$((HITS + MISSING))
if [ "$TOTAL" -eq 0 ]; then
  echo "全部通过。"
  exit 0
fi
echo "硬问题 $MISSING 处，旧路径引用 $HITS 处。"
[ "$STRICT" = "1" ] && exit 1
exit 0
