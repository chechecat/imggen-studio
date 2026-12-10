#!/bin/sh
# 每日维护：备份数据库 + 清理临时文件。
#
# 路径注意：应用已迁到 /srv/imggen（服务以 imggen 用户运行）。
# 此脚本原先把 /root/imggen 写死，迁移后它会一直备份那份不再更新的旧库，
# 表面上"每天有备份"，实际备份停在迁移那一刻。
set -e
BACKUP_DIR=/root/imggen-backups
APP_DIR=/srv/imggen

mkdir -p "$BACKUP_DIR"
TS=$(date +%Y%m%d-%H%M%S)

# 用 sqlite3 .backup 而不是 cp：WAL 模式下直接拷贝主库可能拿到不一致的快照
sqlite3 "$APP_DIR/data/app.db" ".backup '$BACKUP_DIR/app-$TS.db'"
chmod 600 "$BACKUP_DIR/app-$TS.db"

# 数据库备份留 14 天
find "$BACKUP_DIR" -name 'app-*.db' -mtime +14 -delete

# 临时文件留 7 天
find "$APP_DIR/tmp" -mindepth 1 -mtime +7 -delete 2>/dev/null || true

# 顺手清掉已过期会话与老审计，避免表无限增长
sqlite3 "$APP_DIR/data/app.db" \
  "DELETE FROM sessions WHERE expires_at <= strftime('%Y-%m-%dT%H:%M:%S','now');" 2>/dev/null || true
