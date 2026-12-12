# imggen-studio 项目上下文

> 新窗口先读本文件，再读 `README.md`；生产运维细节在本地 `../imggen/PROJECT_HANDOFF.md`（含服务器地址，未提交到公开仓库）。

## 一句话

「艺术工坊」：自托管的 AI 图片 / 视频创作工作台。Flask 后端 + 原生 JS 前端（已拆分为 shell + app.css + app.js + login.html），通过 SSH 把任务交给 ComfyUI GPU 后端；支持智能换衣、换脸、智能姿势、自由组合、图生视频、会员体系与社交登录。

## 代码与线上

- 公开仓库：`https://github.com/chechecat/imggen-studio`（账号 `chechecat`）
- GitHub Pages 静态预览：`https://chechecat.github.io/imggen-studio/`
- 生产部署：**artcat.uk（RackNerd VPS）**，`/srv/imggen`，用户 `imggen`，gunicorn，`127.0.0.1:18700`，Cloudflare 前置；SSH/路径细节见本地交接文档
- GPU：AutoDL RTX 4090D 24GB，ComfyUI 8188；MiniMax 隔离 ComfyUI 8189

## 关键文件

- `app.py`：Flask 主应用；生成队列、任务、素材、提示词、部署接口
- `user_system.py`：SQLite 用户/session/OAuth/邀请码/积分/会员/18+ 声明/审计/存储配额
- `static/index.html`：前端 shell
- `static/app.js`、`static/app.css`、`static/login.html`：主应用 / 样式 / 登录页
- `static/costume_sheets/`、`static/img/`：服装拼图和图片资源
- `watermark.py`、`watermark_detect.py`：水印检测/处理
- `account_mail.py`：注册/验证/找回邮件
- `nowpay.py`：会员支付
- `static/account-email.html`、`static/advanced.html`：邮件确认页 / 高级页
- `docs/deploy-and-ops.md`：artcat VPS 部署/备份/权限/缓存/事故记录
- `docs/index.html`：GitHub Pages 演示副本（旧单文件版，尚未跟新前端同步）
- `docs/demo-api.js`、`docs/demo.js`、`docs/demo.css`：仅演示页使用
- `docs/superpowers/specs/`、`docs/superpowers/plans/`：用户系统设计/实现计划
- `tests/`：pytest 测试
- `scripts/migrate_user_data.py`：旧数据迁移

## 常用命令

```bash
python -m pytest tests -q          # 当前 427 个测试
python app.py                      # 本地启动，默认 127.0.0.1:18700
```

## 用户系统

- 公开注册 + 邀请码/管理员审核；`pending` 不能生成
- 管理员：审批、封禁、积分、邀请码、开通/取消会员、删除账号、会员申请审核
- 积分预扣；系统执行失败返还；没有现金退款
- 数据隔离：任务/结果/历史/收藏按 `owner_id`；素材分公开/私有
- 无审查：会员 + 本人 18+ 声明（`adult_ack_version`），会员可自助开启；服务端 `_adult_access()` 统一判断
- `users.adult_allowed` / `sessions.adult_unlocked` 是旧门禁遗留字段，已不参与判断
- 支持 GitHub / Google OAuth（环境变量开启）
- 管理员由 `ADMIN_EMAIL` / `ADMIN_PASSWORD` 环境变量初始化；密码文件在服务器，不在仓库
- 前端新增 HUD 状态栏、会员 CTA、遮罩切换、账户 chip；登录页服务端渲染 OAuth 按钮

## 开发约定

- 前端无构建，但已拆分为 `static/index.html` + `app.css` + `app.js` + `login.html`；改完检查 JS 语法。
- 不要把 `data/`、`out/`、`.env`、数据库、用户素材、密钥提交到仓库。
- 静态演示页仍是旧单文件版，和新前端已分叉；同步 Pages 需要重新生成 `docs/`（保留 banner、demo-api.js、demo.js）。
- 公开仓库里不要写服务器 IP、密码、Token、私钥。
- 生产部署前先读 `../imggen/PROJECT_HANDOFF.md`，使用 gzip + sha256 校验 + 备份，不要直接覆盖。

## 当前状态（2026-12-12）

- **artcat.uk 才是最新线上**；2026-12-12 已把 artcat 代码同步到本地，提交 `6b42b2a`。
- artcat 已包含会员、OAuth、邮件验证/找回、NowPay、HUD、前端拆分、水印、任务热冷存储等。
- **本地 `tests/` 仍是旧版测试**：同步后 30 failed / 397 passed，测试预期与 artcat 新行为不一致，需要按新代码更新，不能当回归结论。
- 线上：`/srv/imggen` + gunicorn + 用户 `imggen`；数据在 `/var/lib/imggen/data`。
- VNCCS 姿势库（「动画库」）已常驻 VPS `data/vnccs_poses`（15MB / 314 个 webp），
  列表与缩略图不再依赖 GPU 在线；GPU 更新后用 `scripts/sync_vnccs_poses.sh` 同步。
- 测试：本地 427 passed，但可能不覆盖 artcat 新增的邮件/支付模块。
- 静态 `docs/` 是旧演示，不是新前端，也不是真实后端。
- 部署前必读 `docs/deploy-and-ops.md`，不要按旧京东云流程操作。
