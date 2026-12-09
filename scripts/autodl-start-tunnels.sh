#!/bin/bash
# 启动/保持 Cloudflare 隧道（AutoDL 容器没有 systemd 也没有 cron，只能靠这个脚本）
# 用法：bash /root/start-tunnels.sh [start|stop|restart|status|watch]
#
#   start    启动隧道，并顺带拉起看护进程（隧道掉了 60 秒内自动拉回）
#   watch    只跑看护循环（前台，正常情况由 start 用 setsid 拉起）
#   stop     先停看护再停隧道，避免看护把刚停的隧道又拉起来
#
# 两个坑：
# 1. cloudflared 收到 SIGTERM 后会先尝试优雅关闭，quic 卡住时可能几十秒不退，
#    所以 stop 必须「先 TERM、等一会儿、再 KILL」，否则 restart 会留下重复进程。
# 2. 不能用 pgrep -f 判断「看护是否在跑」——调用方的父 shell 命令行里也含有同样的
#    字符串，会把自己也算进去，导致看护误判后立即退出。看护用 PID 文件认自己。
set -u

BIN=/root/cloudflared
TOKEN_FILE=/root/.cloudflared_token
LOG=/root/cloudflared.log
PIDFILE=/root/.cloudflared-watch.pid
PATTERN='cloudflared tunnel run'

[ -x "$BIN" ] || { echo "缺少 $BIN"; exit 1; }
[ -s "$TOKEN_FILE" ] || { echo "缺少 $TOKEN_FILE"; exit 1; }
TOKEN=$(tr -d '\r\n' < "$TOKEN_FILE")

pids() { pgrep -f "$PATTERN" 2>/dev/null | sort -n; }
count() { pids | grep -c . ; }

watch_pid() {
  local p
  [ -f "$PIDFILE" ] || return 1
  p=$(cat "$PIDFILE" 2>/dev/null)
  [ -n "$p" ] && kill -0 "$p" 2>/dev/null && { echo "$p"; return 0; }
  return 1
}
watcher_running() { watch_pid >/dev/null; }

stop_all() {
  local p
  for p in $(pids); do kill "$p" 2>/dev/null; done
  for _ in $(seq 1 15); do
    [ "$(count)" -eq 0 ] && return 0
    sleep 1
  done
  echo "优雅关闭超时，强制结束"
  for p in $(pids); do kill -9 "$p" 2>/dev/null; done
  sleep 2
  [ "$(count)" -eq 0 ]
}

start() {
  cd /root || exit 1
  setsid nohup "$BIN" tunnel run --token "$TOKEN" >>"$LOG" 2>&1 </dev/null &
  sleep 8
  if [ "$(count)" -ge 1 ]; then
    echo "$(date '+%F %T') cloudflared 已启动 pid=$(pids | tr '\n' ' ')" >>"$LOG"
    echo "cloudflared 已启动 pid=$(pids | tr '\n' ' ')"
    return 0
  fi
  echo "cloudflared 启动失败，最后几行日志："
  tail -n 8 "$LOG"
  return 1
}

stop_watcher() {
  local p
  if p=$(watch_pid); then
    kill "$p" 2>/dev/null
    sleep 1
    kill -9 "$p" 2>/dev/null
  fi
  rm -f "$PIDFILE"
}

watch() {
  if watcher_running; then
    echo "看护已在运行 pid=$(watch_pid)"
    exit 0
  fi
  echo $$ >"$PIDFILE"
  trap 'rm -f "$PIDFILE"' EXIT
  while true; do
    sleep 20
    if [ "$(count)" -eq 0 ]; then
      echo "$(date '+%F %T') 检测到隧道不在，自动拉起" >>"$LOG"
      start >>"$LOG" 2>&1
    fi
  done
}

ensure_watch() {
  if watcher_running; then
    echo "看护已在运行 pid=$(watch_pid)"
    return 0
  fi
  rm -f "$PIDFILE"
  setsid nohup bash "$0" watch >>"$LOG" 2>&1 </dev/null &
  sleep 2
  if watcher_running; then
    echo "看护已启动 pid=$(watch_pid)"
  else
    echo "看护启动失败，见 $LOG"
    return 1
  fi
}

case "${1:-start}" in
  status)
    if [ "$(count)" -eq 0 ]; then echo "隧道 stopped"; else echo "隧道 running pid=$(pids | tr '\n' ' ')  (进程 $(count))"; fi
    if watcher_running; then echo "看护 running pid=$(watch_pid)"; else echo "看护 stopped"; fi
    ;;
  stop)
    stop_watcher
    stop_all && echo "已停止" || { echo "停止失败"; exit 1; }
    ;;
  restart)
    stop_watcher
    stop_all
    start && ensure_watch
    ;;
  watch)
    watch
    ;;
  start)
    if [ "$(count)" -ge 1 ]; then
      echo "隧道已在运行 pid=$(pids | tr '\n' ' ')"
    else
      start || exit 1
    fi
    ensure_watch
    ;;
  *)
    echo "用法: $0 [start|stop|restart|status|watch]"; exit 2
    ;;
esac
