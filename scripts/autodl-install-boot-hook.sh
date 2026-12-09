#!/bin/bash
# 在 AutoDL 容器内安装/检查开机自启钩子。
#
# 背景（2026-12-10 实测）：
#   AutoDL 普通容器实例没有 API 关机/开机能力，也没有 systemd / cron。
#   平台会在容器启动时执行 /etc/autodl.sh —— 这是唯一可靠的自启入口。
#   实测：容器被 /usr/bin/shutdown 关掉后约 43 秒重启，supervisord 02:25:33 起来，
#   而 /etc/autodl.sh 里的反向隧道在 02:25:27 已重建；同样时刻 cloudflared 却没起，
#   因为当时它不在这个脚本里。
#
# 用法（在 AutoDL 容器内，root）：
#   bash autodl-install-boot-hook.sh          # 安装并自检
#   bash autodl-install-boot-hook.sh --check  # 只看现状，不改动
set -u

BOOT=/etc/autodl.sh
CHECK_ONLY=0
[ "${1:-}" = "--check" ] && CHECK_ONLY=1

echo "== 当前 $BOOT =="
if [ -f "$BOOT" ]; then
  cat -n "$BOOT"
else
  echo "(不存在，将创建)"
fi

# 两个必须自启的组件
need_cf=1
grep -q 'start-tunnels.sh' "$BOOT" 2>/dev/null && need_cf=0

echo
echo "== 自检 =="
printf '%-34s %s\n' "cloudflared 隧道(http 39100)" "$([ "$need_cf" = 0 ] && echo 已登记 || echo '未登记 ← 需修复')"
printf '%-34s %s\n' "反向隧道(39085)" "$(grep -q 'imggen-racknerd' "$BOOT" 2>/dev/null && echo 已登记 || echo '未登记 ← 需修复')"

if [ "$CHECK_ONLY" = 1 ]; then
  echo
  echo "--check 模式，不修改"
  exit 0
fi

if [ "$need_cf" = 0 ]; then
  echo
  echo "无需改动"
  exit 0
fi

cp -a "$BOOT" "$BOOT.bak-$(date +%Y%m%d-%H%M%S)" 2>/dev/null || true
cat >> "$BOOT" <<'EOF'

# Cloudflare tunnel (imggen)：与反向隧道并存，二者互不依赖。
# 容器重启后若不拉起，RackNerd 只能走 39085 反向隧道，Cloudflare 那条腿会断。
if [[ -x /root/start-tunnels.sh ]]; then
    /usr/bin/nohup bash /root/start-tunnels.sh start </dev/null >>/root/cloudflared.log 2>&1 &
fi
EOF
chmod 700 "$BOOT"
echo
echo "已追加 cloudflared 自启。验证方式："
echo "  pkill -9 -f 'cloudflared tunnel run'; pkill -9 -f 'start-tunnels.sh watch'"
echo "  bash /etc/autodl.sh; sleep 8; pgrep -f 'cloudflared tunnel run'"
