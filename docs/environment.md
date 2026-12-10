# 依赖与运行环境（2026-12-10 迁移后）

## venv 搬家了

**`/root/venv` → `/srv/venv`**

原因：服务改为以 `imggen` 用户运行，而 `/root` 是 `700`，非 root 用户无法穿过。
venv 里的可执行文件靠自身路径推导 `sys.prefix`，所以整体搬移是安全的，
但 `pip` / `gunicorn` / `flask` 等脚本的 shebang 原本写死
`#!/root/venv/bin/python`，已批量改为 `/srv/venv/bin/python`。

```bash
# 正确
/srv/venv/bin/pip install <pkg>
/srv/venv/bin/python -m pytest

# 错误（会失败或装到错误位置）
/root/venv/bin/pip install <pkg>
```

## 当前依赖版本

实测（`/srv/venv/bin/python`）：

| 组件 | 版本 |
|---|---|
| Python | 3.11.2 |
| Flask | 3.1.3 |
| Werkzeug | （随 Flask） |
| gunicorn | 27.0.1 |
| Pillow | 已安装（图片处理） |

## 新增依赖时注意

1. **必须用 `/srv/venv/bin/pip`**
2. **装完保持 root 属主、world-readable**：
   ```bash
   chown -R root:root /srv/venv
   chmod -R a+rX /srv/venv
   find /srv/venv/bin -maxdepth 1 -type f -perm -u+x -exec chmod 755 {} \;
   ```
   否则新装脚本的 shebang/权限可能让 `imggen` 用户执行失败。
3. **新脚本的 shebang 要指向 `/srv/venv/bin/python`**，不是 `/root/venv`。

## 服务以什么身份跑

```
systemctl show imggen -p User   →  User=imggen
ps -o user= -C gunicorn         →  imggen
```

加固项（写在 `/etc/systemd/system/imggen.service`）：

```
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=/srv/imggen/data /srv/imggen/out /srv/imggen/tmp /srv/imggen/.gunicorn
```

**新增需要写入的目录，必须同步加进 `ReadWritePaths`，且目录要预先存在**，
否则服务会以 `status=226/NAMESPACE` 启动失败（这个坑踩过）。

## 运维脚本清单

| 脚本 | 作用 | 调度 |
|---|---|---|
| `/usr/local/bin/imggen-maint.sh` | 每日备份数据库 + 清临时文件 + 清过期会话 | cron 3:30 |
| `/usr/local/bin/imggen-idle-shutdown.sh` | AutoDL 空闲 30 分钟自动关机 | cron 每 5 分钟 |
| `/usr/local/bin/imggen-backup.sh` | 手动备份单文件（内容哈希命名，留 5+1 份） | 部署时手动 |
| `/usr/local/bin/imggen-prune.sh` | 历史数据保留（默认 90 天） | cron 每周日 4:17 |
| `/usr/local/bin/imggen-selfcheck.sh` | 以服务用户身份检查权限 | 部署后手动 |
| `/usr/local/bin/imggen-check-paths.sh` | 扫残留 `/root/imggen` 引用 | 部署后手动 |

### 部署后应当跑这两个

```bash
/usr/local/bin/imggen-selfcheck.sh      # 权限
/usr/local/bin/imggen-check-paths.sh --strict   # 路径残留，有问题的退出码 1
```

## 为什么会有"路径残留"这个检查

迁移当天踩了两个安静的 bug：

- `imggen-maint.sh` 写死 `/root/imggen/data/app.db` → 一直在备份那份不再更新的旧库
- `imggen-idle-shutdown.sh` 写死 `/root/imggen/data/jobs.json` → 读旧文件判定"空闲"，
  会在用户排队时关掉 GPU

两个都不报错。`imggen-check-paths.sh` 就是为了把这类问题变成一次可见检查。

## 环境变量（`.env`）

| 变量 | 必需 | 作用 |
|---|---|---|
| `TURNSTILE_SITE_KEY` / `TURNSTILE_SECRET_KEY` | 否 | 注册页人机验证；缺一个就整个关闭 |
| `OAUTH_BASE_URL` | 否 | 拼 OAuth 回调地址，默认 `https://artcat.uk` |
| `GITHUB_CLIENT_ID` / `GITHUB_CLIENT_SECRET` | 否 | GitHub 登录；缺一个就不显示按钮 |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | 否 | Google 登录；同上 |

社交登录的配置步骤见 `docs/oauth.md`。

## AutoDL 侧

- SSH 私钥：`/srv/imggen/.ssh/autodl_ed25519`（属主 `imggen`，600）
- SSH 配置：`/srv/imggen/.ssh/config`，用 `Match originalhost ... exec` 把
  `connect.westc.seetacloud.com:39085` 改写到 `127.0.0.1:39100`（Cloudflare 隧道）
- 关机后无法远程开机，必须去 AutoDL 控制台点
  
  临时禁用自动关机：
  ```bash
  touch /srv/imggen/data/no_auto_shutdown
  ```
