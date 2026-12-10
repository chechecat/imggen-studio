# imggen-studio 项目上下文

> 新窗口先读本文件，再读 `README.md`；生产运维细节在本地 `../imggen/PROJECT_HANDOFF.md`（含服务器地址，未提交到公开仓库）。

## 一句话

「艺术工坊」：自托管的 AI 图片 / 视频创作工作台。Flask 单文件后端 + 原生 JS 前端，通过 SSH 把任务交给 ComfyUI GPU 后端；支持智能换衣、换脸、智能姿势、自由组合、图生视频。

## 代码与线上

- 公开仓库：`https://github.com/chechecat/imggen-studio`（账号 `chechecat`）
- GitHub Pages 静态预览：`https://chechecat.github.io/imggen-studio/`
- 生产部署：京东云 `/root/imggen`，systemd `imggen`，本机 `127.0.0.1:18700`，Nginx `/gen/` + Basic Auth
- GPU：AutoDL RTX 4090D 24GB，ComfyUI 8188；MiniMax 隔离 ComfyUI 8189

## 关键文件

- `app.py`：Flask 主应用；生成队列、任务、素材、提示词、部署接口
- `user_system.py`：SQLite 用户/session/邀请码/积分/18+ 权限
- `static/index.html`：整个前端（内嵌 CSS/JS）
- `docs/index.html`：GitHub Pages 演示副本（带 mock API / 示例图 / banner）
- `docs/demo-api.js`、`docs/demo.js`、`docs/demo.css`：仅演示页使用
- `docs/superpowers/specs/`、`docs/superpowers/plans/`：用户系统设计/实现计划
- `tests/`：pytest 测试
- `scripts/migrate_user_data.py`：旧数据迁移

## 常用命令

```bash
python -m pytest tests -q
python app.py                      # 本地启动，默认 127.0.0.1:18700
```

## 用户系统

- 公开注册 + 邀请码/管理员审核；`pending` 不能生成
- 管理员：审批、封禁、积分、邀请码、开通/取消会员、删除账号
- 积分预扣；系统执行失败返还；没有现金退款
- 数据隔离：任务/结果/历史/收藏按 `owner_id`；素材分公开/私有
- 无审查：会员 + 本人 18+ 声明（`adult_ack_version`），会员可自助开启；提示词/姿势/接口素材服务端过滤
- `users.adult_allowed` / `sessions.adult_unlocked` 是旧门禁遗留字段，已不参与判断
- 管理员由 `ADMIN_EMAIL` / `ADMIN_PASSWORD` 环境变量初始化；密码文件在服务器，不在仓库

## 开发约定

- 前端是单文件、无构建；改完必须检查 JS 语法。
- 不要把 `data/`、`out/`、`.env`、数据库、用户素材、密钥提交到仓库。
- 静态演示页与生产前端会分叉：生产改完 `static/index.html` 后，若需要同步 Pages，重新生成 `docs/index.html`（保留 banner、demo-api.js、demo.js）。
- 公开仓库里不要写服务器 IP、密码、Token、私钥。
- 生产部署前先读 `../imggen/PROJECT_HANDOFF.md`，使用 gzip + sha256 校验 + 备份，不要直接覆盖。

## 当前限制

- 生产演示仍是 HTTP + Nginx Basic Auth，公开注册前必须上 HTTPS。
- 静态 `docs/` 是演示，不是真实后端。
- 成人内容权限目前保护 API 素材；内置服装数据仍嵌在前端，服装按非敏感素材处理。
- 没有在线支付、邮件验证/找回密码、开放 API Key。
