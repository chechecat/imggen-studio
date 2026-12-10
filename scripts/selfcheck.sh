#!/bin/bash
# 以服务用户身份检查关键路径，不碰业务逻辑。
# 用 runuser 而不是 sudo：这台机器没装 sudo，且 runuser 是 util-linux 自带的。
set -u
U=imggen
AS="runuser -u $U --"

for p in /srv/imggen /srv/imggen/data /srv/imggen/out /srv/imggen/tmp /srv/imggen/static /srv/imggen/data/prompts; do
  if $AS test -r "$p" && $AS test -x "$p"; then
    echo "OK   read+exec  $p"
  else
    echo "FAIL read+exec  $p"
  fi
done

for p in /srv/imggen/data /srv/imggen/out /srv/imggen/tmp; do
  if $AS test -w "$p"; then echo "OK   write      $p"; else echo "FAIL write      $p"; fi
done

if $AS test -r /srv/imggen/.ssh/autodl_ed25519; then
  echo "OK   ssh key readable"
else
  echo "FAIL ssh key readable"
fi
if $AS test -r /srv/imggen/.ssh/config; then
  echo "OK   ssh config readable"
else
  echo "FAIL ssh config readable"
fi

if $AS /srv/venv/bin/python -c "
import sqlite3, sys
c = sqlite3.connect('/srv/imggen/data/app.db')
print('OK   sqlite readable, users =', c.execute('select count(*) from users').fetchone()[0])
" 2>&1 | tail -2; then :; else
  echo "FAIL sqlite"
fi

# SQLite 需要能写：开 WAL 会建 -wal/-shm
if $AS /srv/venv/bin/python -c "
import sqlite3
c = sqlite3.connect('/srv/imggen/data/app.db')
c.execute('PRAGMA journal_mode=WAL')
c.execute('CREATE TABLE IF NOT EXISTS _perm_probe(x)')
c.execute('DROP TABLE _perm_probe')
c.commit(); c.close()
print('OK   sqlite writable')
" 2>&1 | tail -2; then :; else
  echo "FAIL sqlite writable"
fi

# HOME 必须可写，gunicorn 控制 socket 放这里
if $AS test -w /srv/imggen; then echo "OK   HOME writable"; else echo "FAIL HOME writable"; fi
