#!/bin/bash
# 把应用从 root 迁到专用低权限用户。
#
# 为什么必须搬目录：/root 是 700，任何非 root 用户都无法穿过它；
# 把 /root 放宽到 711 等于把整个 /root 暴露给系统上任意用户，不划算。
# 所以搬到 /srv/imggen。
#
# 关键依赖（容易踩）：
#   1. SSH_KEY 指向 /root/.ssh/autodl_ed25519，需要复制并改权限；
#   2. ~/.ssh/config 里有 Match 规则（39085 -> 127.0.0.1:39100），
#      且 UserKnownHostsFile 写的是 /root/... 绝对路径，必须改；
#   3. gunicorn 的控制 socket 在 $HOME/.gunicorn，HOME 必须可写；
#   4. SQLite 需要目录可写（WAL 文件与主库同目录）；
#   5. out/、tmp/、data/ 都需要写权限。
set -euo pipefail

OLD=/root/imggen
NEW=/srv/imggen
USER_NAME=imggen

echo "=== 1. 创建用户 ==="
if ! id "$USER_NAME" >/dev/null 2>&1; then
  useradd --system --create-home --home-dir /srv/imggen --shell /usr/sbin/nologin "$USER_NAME"
  echo "已创建 $USER_NAME"
else
  echo "$USER_NAME 已存在"
fi

echo "=== 2. 复制目录 ==="
if [ -e "$NEW/app.py" ]; then
  echo "$NEW 已有应用文件，中止以免覆盖"
  exit 1
fi
# 拷内容进去：$NEW 是 useradd 建的家目录，不能把整个 $OLD 套成子目录
cp -a "$OLD/." "$NEW/"
echo "已复制: $(du -sh "$NEW" | cut -f1)"

echo "=== 3. 迁移 SSH 凭据 ==="
install -d -m 700 -o "$USER_NAME" -g "$USER_NAME" "$NEW/.ssh"
for f in autodl_ed25519 autodl_ed25519.pub imggen-autodl-known-hosts config; do
  if [ -f "/root/.ssh/$f" ]; then
    install -m 600 -o "$USER_NAME" -g "$USER_NAME" "/root/.ssh/$f" "$NEW/.ssh/$f"
    echo "  复制 $f"
  fi
done
# config 里的绝对路径要指向新家
sed -i "s#/root/.ssh/#$NEW/.ssh/#g" "$NEW/.ssh/config"
grep -n "UserKnownHostsFile" "$NEW/.ssh/config" || true

echo "=== 4. 目录归属与权限 ==="
chown -R "$USER_NAME:$USER_NAME" "$NEW"
# 只给属主读写可执行，others 全部收回
chmod -R o-rwx "$NEW"
chmod 600 "$NEW/.env" 2>/dev/null || true
chmod 600 "$NEW/.ssh"/* 2>/dev/null || true
chmod 700 "$NEW/.ssh"
ls -ld "$NEW" "$NEW/.ssh"

echo "=== 5. 允许 $USER_NAME 读取自己的 known_hosts（已在步骤 3 处理） ==="

echo "=== 6. 生成启动前自检脚本 ==="
cat > /usr/local/bin/imggen-selfcheck.sh <<'CHECK'
#!/bin/bash
# 以服务用户身份检查关键路径，不碰业务逻辑
set -u
U=imggen
for p in /srv/imggen/data /srv/imggen/out /srv/imggen/tmp /srv/imggen/.ssh /srv/imggen/static; do
  if sudo -u "$U" test -r "$p" && sudo -u "$U" test -x "$p"; then
    echo "OK   read+exec  $p"
  else
    echo "FAIL read+exec  $p"
  fi
done
for p in /srv/imggen/data /srv/imggen/out /srv/imggen/tmp; do
  if sudo -u "$U" test -w "$p"; then echo "OK   write      $p"; else echo "FAIL write      $p"; fi
done
if sudo -u "$U" test -r /srv/imggen/.ssh/autodl_ed25519; then
  echo "OK   ssh key readable"
else
  echo "FAIL ssh key readable"
fi
if sudo -u "$U" /root/venv/bin/python -c "import sqlite3,sys; c=sqlite3.connect('/srv/imggen/data/app.db'); c.execute('select count(*) from users').fetchone(); print('OK   sqlite readable')" 2>/dev/null; then :; else
  echo "FAIL sqlite readable"
fi
CHECK
chmod 755 /usr/local/bin/imggen-selfcheck.sh
echo "自检脚本: /usr/local/bin/imggen-selfcheck.sh"

echo "=== 完成。下一步由人来改 systemd 并验证 ==="
