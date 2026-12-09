#!/bin/bash
# 启动/保持 Cloudflare 隧道（AutoDL 容器没有 systemd，只能手动或由平台开机脚本调用）
# 用法：bash /root/start-tunnels.sh [start|stop|restart|status]
#
# 注意：cloudflared 收到 SIGTERM 后会先尝试优雅关闭，quic 连接卡住时可能几十秒不退，
# 所以 stop 必须「先 TERM、等一会儿、再 KILL」，否则 restart 会留下重复进程。
set -u

BIN=/root/cloudflared
TOKEN_FILE=/root/.cloudflared_token
LOG=/root/cloudflared.log
PATTERN='cloudflared tunnel run'

[ -x "$BIN" ] || { echo "缺少 $BIN"; exit 1; }
[ -s "$TOKEN_FILE" ] || { echo "缺少 $TOKEN_FILE"; exit 1; }
TOKEN=$(tr -d '\r\n' < "$TOKEN_FILE")

pids() { pgrep -f "$PATTERN" 2>/dev/null | sort -n; }
count() { pids | grep -c . ; }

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
    echo "cloudflared 已启动 pid=$(pids | tr '\n' ' ')"
  else
    echo "cloudflared 启动失败，最后几行日志："
    tail -n 8 "$LOG"
    exit 1
  fi
}

case "${1:-start}" in
  status)
    if [ "$(count)" -eq 0 ]; then
      echo "stopped"
    else
      echo "running pid=$(pids | tr '\n' ' ')  (进程数 $(count))"
    fi
    ;;
  stop)
    stop_all && echo "已停止" || { echo "停止失败"; exit 1; }
    ;;
  restart)
    stop_all
    start
    ;;
  start)
    if [ "$(count)" -ge 1 ]; then
      echo "已在运行 pid=$(pids | tr '\n' ' ')"
    else
      start
    fi
    ;;
  *)
    echo "用法: $0 [start|stop|restart|status]"; exit 2
    ;;
esac
