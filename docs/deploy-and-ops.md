# 部署与运维（2026-12-10 之后）

## 路径变了

应用不再在 `/root/imggen`，而是 **`/srv/imggen`**。

原因：服务改为以低权限用户 `imggen` 运行，而 `/root` 是 `700`，
非 root 用户无法穿过它。把 `/root` 放宽等于把整个 root 家目录暴露给系统上
任意用户，不划算，所以整体搬到 `/srv/imggen`。

| 项目 | 旧 | 新 |
|---|---|---|
| 应用目录 | `/root/imggen` | `/srv/imggen` |
| Python 环境 | `/root/venv` | `/srv/venv` |
| SSH 私钥 | `/root/.ssh/autodl_ed25519` | `/srv/imggen/.ssh/autodl_ed25519` |
| 备份 | `/root/imggen-backups` | 不变（仍由 root 持有） |
| 服务用户 | root | `imggen` |

`/root/imggen` 仍保留一份旧副本，仅作回滚参考，**不要再去改它**。

## 部署步骤

```bash
# 1. 上传到 /tmp
# 2. 备份（自动命名含内容哈希，只留最近 5 份 + 最早 1 份）
/usr/local/bin/imggen-backup.sh app.py
/usr/local/bin/imggen-backup.sh user_system.py
/usr/local/bin/imggen-backup.sh static/index.html
sqlite3 /srv/imggen/data/app.db ".backup /root/imggen-backups/app-$(date +%Y%m%d-%H%M%S).db"

# 3. 安装（必须保持 imggen 属主，否则服务读不到）
install -m 644 -o imggen -g imggen /tmp/new_app.py /srv/imggen/app.py
install -m 644 -o imggen -g imggen /tmp/new_us.py  /srv/imggen/user_system.py
install -m 644 -o imggen -g imggen /tmp/new_ix.html /srv/imggen/static/index.html

# 4. 重启并验证
systemctl restart imggen
systemctl is-active imggen nginx imggen-cf-access
sha256sum /srv/imggen/app.py
ps -o user= -C gunicorn | head -1     # 必须是 imggen
```

## 权限自检

```bash
/usr/local/bin/imggen-selfcheck.sh
```
应全部 `OK`。它检查的是「以 imggen 身份能否读写」关键路径，
比「服务是否 active」更能发现权限问题。

## 系统加固已开启

`imggen.service` 里有：

```
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=/srv/imggen/data /srv/imggen/out /srv/imggen/tmp /srv/imggen/.gunicorn
```

含义：整个文件系统只读，只有那四个目录可写。
**新增需要写入的目录时，必须同时加到 `ReadWritePaths`，否则服务会以
`status=226/NAMESPACE` 启动失败**（本目录必须在配置前已存在）。

## 管理员凭据

`/srv/imggen/.env` 里已经**没有** `ADMIN_EMAIL` / `ADMIN_PASSWORD`。
管理员账号改用脚本创建：

```bash
runuser -u imggen -- /srv/venv/bin/python /srv/imggen/scripts/create_admin.py
# 重置已有账号：
runuser -u imggen -- /srv/venv/bin/python /srv/imggen/scripts/create_admin.py \
    --email admin@minimg.local --reset
```

为什么删：那份明文密码等于把管理员权限写在磁盘上，而账号早就建好了，
`_bootstrap_admin()` 之后再也不会用到它。

## 日志

`journald` 已限制到 200M / 单文件 50M / 保留 30 天
（`/etc/systemd/journald.conf.d/99-imggen-limit.conf`）。

## 审计日志

管理后台 → 操作日志，数据在 `audit_log` 表，保留最近 20000 条。
覆盖：注册、登录、登录失败、改密码、审核、封禁、解封、改积分、
改无审查权限、改存储额度、重置密码、强制下线、生成/作废邀请码。
只读，界面不提供删除。

## 生成后端（AutoDL）缓存模式

`/root/start_comfy.sh` 里 ComfyUI 必须用 `--cache-classic`，**不要再用 `--cache-none`**。

原因（实测 2026-12-10）：`--cache-none` 会让每张图都重新把三个模型读进显存
（QwenImage21TEModel_ 8.9GB + QwenImage21 6.9GB + WanVAE 0.6GB），
日志里 8 次 prompt 出现 23 行 `loaded completely`，单张白花约 6.5 秒。
换成 `--cache-classic` 后模型常驻显存（占用约 19–21GB / 24GB），
ComfyUI 自报执行时间从 17 秒降到 8 秒，4 步快速模式端到端 38 秒 → 13 秒。

实例重建后要重新确认这一行：

    grep cache /root/start_comfy.sh

若视频（i2v）需要更多显存，ComfyUI 会自动驱逐已缓存的模型，属于正常行为。
已知与缓存模式无关的问题：TurboWan 工作流的 T5 文本编码器指向
`/root/autodl-fs/bench-i2v-20261205/models/models_t5_umt5-xxl-enc-bf16.pth`，
该文件在本实例上不存在，i2v 会以 FileNotFoundError 失败。

## 快速模式耗时基线（2026-12-10 实测，同参数连跑 6 次）

参数：底模人像 B + 加速 4 步 LoRA，steps=4，3:4 → 1152×1536，单张，纯提示词。

| 指标 | 实测 |
|---|---|
| 稳态平均（6 次） | 12.8 s |
| 稳态中位数 | **11.8 s** |
| 最好 / 最差 | 11.4 s / 16.3 s（首次含模型入显存） |
| 优化前 | 38.3 s（三次一致） |

11.8 s 的构成：ComfyUI 自报执行 8.0 s，SSH 启动 0.5 s、轮询发现 0.9 s、
远端转 WebP 并直接回传 1.1 s、站内准备 0.5 s。
也就是说**真正算图占 68%**，工程开销已经从 31 s 压到约 4 s。
再往下压只能动生成本身（步数、分辨率、采样器），那是画质取舍，需产品决策。

## 原图上传也会拖慢任务（2026-12-10 定位并修复）

AutoDL 上行实测只有 **26–31 KB/s**。一张 696KB 的 PNG 原图要传 22–27 秒，
比生成本身（同参数 6–10 秒）还慢 —— 用户看到的「38.4 秒」里有 26 秒是在传文件。

修复：`run_item` 里上传前先转 JPEG q92（只对 >256KB 的照片类格式）；
同一张图 696KB → 136KB，上传 22–27 秒 → 4.6 秒。实测改图任务 39.6 s → 22.0 s。

连带的两处优化：
- 远端 `mkdir` 从每张图一次改成整个任务一次（省 N-1 个 SSH 往返）；
- `timings.marks` 新增 `upload`，以后再慢能一眼看出是不是卡在传输。

判断方法：任务的 `timings.marks.upload` 若接近总耗时，就是传输问题，不是 GPU。

## 前端静态资源拆分（2026-12-10）

`static/index.html` 曾是 732KB 单文件（CSS 238KB + JS 380KB 全内联），
国内直连实测 0.4–2.5KB/s，一次打开 86 秒到 7 分钟。现已拆成：

| 文件 | 大小 | 缓存策略 |
|---|---|---|
| `static/index.html` | 114KB（gzip 22KB） | `no-cache`（每次验证，可命中 304） |
| `static/app.css` | 101KB（gzip 23KB） | `public, max-age=604800` + `?v=<sha256前10位>` |
| `static/app.js` | 380KB（gzip 107KB） | 同上 |
| `static/img/costume-placeholder.jpg` | 103KB | 同上（原先是 CSS 里的 base64，无法压缩） |

**改前端时的正确顺序**（漏一步就会让用户拿旧文件）：

1. 改 `static/app.css` 或 `static/app.js`（不再改 index.html 里的样式/脚本）
2. 跑 `python scripts/stamp_static.py` 更新 `?v=`
3. 部署顺序：先装 `app.css` / `app.js` / 图片，**最后**装 `index.html`
   （反过来会有一个窗口期引用不存在的文件，页面白屏）

`tests/test_static_split.py` 会断言 `?v=` 与文件哈希一致，忘了第 2 步就失败。

Cloudflare 对 `.css` / `.js` / `.jpg` 会按扩展名自动边缘缓存（实测 MISS → HIT），
无需额外 Cache Rule；HTML 是 `DYNAMIC` 不缓存，靠 304 省流量。

⚠️ Cloudflare 会剥掉源站的 `ETag`，只保留 `Last-Modified`。
所以验证 304 要用 `If-Modified-Since`，用 `If-None-Match` 会看到假的 200。

## 事故记录：给页面配 no-cache 导致「登录页消失」（2026-12-10）

**症状**：用户访问 artcat.uk 看不到登录页，看到的是工作台（或空白）。

**原因**：`/` 这个 URL 的内容取决于登录态 —— 已登录返回 index.html（工作台），
未登录返回 login.html（登录页）。给它配 `no-cache` 后，浏览器会带
`If-Modified-Since` 回来做条件请求。未登录时服务端准备发 login.html（mtime 12:25），
而浏览器缓存的是 index.html（mtime 15:05）；Werkzeug 判断
「login.html 没比 15:05 更新」→ **回 304** → 浏览器继续显示缓存里的工作台。
Cloudflare 又会剥掉源站的 ETag，浏览器只能退回 If-Modified-Since，正好撞上这条路径。

**复现**（修复前）：

    curl -H "If-Modified-Since: <index.html 的时间>" https://artcat.uk/
    -> 304, 0 bytes        # 应该是 200 + login.html

**修复**：`/` 与 `/login` 用 `send_from_directory(..., conditional=False)`，
彻底不参与条件请求；Cache-Control 回到 `no-store, must-revalidate`，
并加 `Vary: Cookie`。回归测试见 `tests/test_cache_policy.py`。

**规律**：内容随会话变化的 URL 一律不能做条件缓存（不能靠 304）。
提速必须靠不随会话变的东西 —— 也就是 `app.css` / `app.js` / 图片。

## 登录页社交按钮必须服务端渲染（2026-12-10）

**症状**：刷新登录页时"页面闪一下，GitHub 按钮弹出来"。

**原因**：按钮原本由前端 `fetch(api/auth/public-config)` 之后插入。
实测按钮出现在导航后 **1263ms**，并且触发了一次影响 `.auth-shell`（整张卡片）
的布局位移（CLS 0.0169）。用户先看到没有社交登录的排版，一秒多后整卡重排。

**修法**：`app.py` 的 `_login_page_html()` 在服务端就把 provider 列表
渲染成 `<a class="oauth-btn">`；`login.html` 里留 `<!--OAUTH_BUTTONS-->` 占位。
按钮随 HTML 一起被解析，首帧布局即最终布局。

实测对比（Playwright + layout-shift observer）：

| | 修复前 | 修复后 |
|---|---|---|
| CLS | 0.0169（1 次位移） | **0**（0 次） |
| 按钮出现时刻 | 1263 ms | **随首帧** |
| 提交按钮 Y（DCL vs 3s 后） | 变化 | **539 → 539（一致）** |

**注意**：`login.html` 仍可被直接打开（`/static/login.html`），那时服务端没参与，
脚本会退回原来的 fetch 方式 —— 所以两套路径都要留着，但正常入口永远走服务端渲染。

改了 `login.html` 或 OAuth 环境变量后无需额外步骤：文件按 mtime 缓存，
provider 列表每次渲染时现查。

## 登录页「整页先偏下、然后往上弹」（2026-12-10，第二轮）

**症状**：上一轮 CLS 已经报 0，但 Windows Chrome 里打开登录页，卡片先在页面下方，
不到一秒又跳上去。

**CLS 为什么看不出来**：这次不是「元素相对视口位移」那类事故，而是两个机制叠在一起：

1. **居中容器是 body 本身**。原样式 `body { min-height:100dvh; display:grid; place-items:center }`，
   body 高度是 auto，文档一变高居中就重算。实测：往 body 末尾插一个 120px 的块，
   `.auth-shell` 的 top **177 → 68（-109px）**。也就是说 Cloudflare 检测脚本、
   浏览器扩展只要往 body 里塞任何有高度的节点，整张卡片就上移一百多像素。
2. **HTML 是分批到达的**。慢网下浏览器边收边排版，卡片先只有半截（矮 → 居中位置靠下），
   后面的字节到了再长高。

限速实测（本地快照 + CDP `Network.emulateNetworkConditions`，1536×864，量「卡片可见期间 top/sh 变化次数」）：

| 限速 | 修复前 | 修复后 |
|---|---|---|
| 24 KB/s | **2 次**：top 369→193→177，高度 126→477→510 | **0 次**，首个可见帧就是 top 177 / h 510 |
| 6 KB/s | **2 次**：同上 | **0 次** |
| 不限速（390×844） | 0 次（top 78 / h 688） | 0 次，几何完全一致 |

**修法**（`static/login.html`）：

- 卡片包进 `.auth-frame`：`position:fixed` + `height:100dvh` + `overflow:auto`，
  `.auth-shell { margin:auto }` 居中。位置只由视口决定，文档长高或 body 被插节点都不影响；
  这个层带背景（`background:inherit`），顺带把别人塞进 body 的东西挡在后面。
  body 只剩字体/文字颜色/画布背景，不再承担居中。
- `.auth-boot .auth-shell { visibility:hidden }`，head 里加类、`</main>` 之后立刻去掉：
  卡片等自己的 HTML 到齐再一次性显示在最终位置。head 里留 4 秒兜底定时器，
  防止末尾脚本没执行时一直白屏。
- 1536×864、390×844 两个视口逐一比过截图，修复前后**逐像素完全一致**（0 像素差），
  也就是说外观没动，只是不再「边长高边跳」。

**守住它的测试**：`tests/test_login_layout_stability.py`（9 条）—— 居中容器必须是固定层、
body 不许退回 grid 居中、卡片必须在 `</main>` 之后才可见、兜底定时器必须在、
按钮/输入框不能被结构改动弄丢。

**注意**：`visibility:hidden` 期间卡片仍然占据布局，所以「不可见时长高」不算用户看到的跳 ——
判断这类问题必须区分「可见期变化」和「不可见期变化」，只看 CLS 或只看首帧高度都不行。

## 「最近生成」只放自己的作品，他人标记只留在生成记录（2026-12-10）

**反馈**：管理员的「最近生成 · 图片 / 视频」里混着别人的图，每张都挂「他人 · 邮箱」
（一屏能数出 6 个 `他人 · pmCPtA · admin@minimg.local`）。
用户的边界：管理员的特权只体现在**生成队列**和**生成记录**能看到别人的东西，
工作台里的「最近生成」应该和普通用户一样。

**改法**（`static/app.js`）：

- `loadRecent()` 遍历 `api/jobs` 时直接跳过 `is_mine === false` 的任务，
  所以「最近生成」的网格、「更多」弹窗、`state.recentMap` 全都只有自己的；
- `renderRecentItem()` 不再挂 `owner-tag`（标签已无处需要）；
- `historyTile()` 的 `owner-tag` 保留不变，`POST /api/history/delete` 删别人的图仍需 `confirm_other`。

**线上实测**（管理员 `linqiyuan2016@gmail.com`，`api/jobs?limit=120` 里 105 条是别人的）：

| 位置 | 结果 |
|---|---|
| 最近生成 · 图片（edit 模式） | 8 个缩略图，0 个他人标记；「更多」弹窗 15 个，0 个标记 |
| 最近生成 · 图片（compose 模式） | 0 个 —— 该管理员自己没跑过 compose，面板显示「暂无」 |
| 生成记录 | 149 个磁贴，17 个「他人 · …」标记（保留） |
| 生成队列 | 当时无排队任务，显示「暂无正在生成或等待的任务」 |

**注意**：面板是按当前模式取的，所以「自己在别的模式生成过」不会出现在当前模式里。
上线后管理员在 compose 模式下看到「暂无」是正常结果，不是坏了。

**守住它的测试**：`tests/test_recent_scope.py`（7 条，源码级断言）——
`loadRecent` 必须在收集文件前跳过别人的任务、`renderRecentItem` 不许再挂 `owner-tag`、
`historyTile` 必须保留 `owner-tag`、全文件 `owner-tag` 只能出现一次。

## 右上角状态条：GPU 灯 / 遮罩 / 获取会员 / 账号（2026-12-10）

**需求**：把侧边栏底部的账号–积分按钮挑到右上角，并在旁边加遮罩开关、获取会员、
GPU 服务器状态灯。

**放在哪里**：`main` 的第一个孩子（`#studio-hud`），普通的流内布局、`justify-content:flex-end`。
没有用 `position:fixed` —— 工作台第三栏就是「最近生成」，浮层会直接盖住缩略图。
代价是所有视图顶部多占一行（41–44px）。

**四个控件**：

| 控件 | 行为 |
|---|---|
| GPU 灯 `#hud-gpu` | 绿=SSH 通且 ComfyUI 200，黄=SSH 通但 ComfyUI 没起，红=SSH 不通，灰脉冲=首次检测中。点一下立即重测，悬停看详情 |
| 遮罩 `#hud-mask` | 和设置页的「默认开启遮罩」共用 `toggleNsfw()`，写同一份 `localStorage['studio.nsfw']` |
| 获取会员 `#hud-member` | 会员/未登录不显示；已提交申请则变灰显示「会员审核中」；点一下进设置页并把申请横幅滚进视野 |
| 账号卡 `#account-box` | 从侧边栏整块搬过来（相同的 id，JS 不用改），显示昵称 + 积分 + 退出 |

**踩到的坑**：`.account-profile-btn` / `.account-logout` 的样式原本全写在 `.studio-sidebar` 下面，
元素一搬出侧边栏就变回 `display:block`，头头像和文字叠成两行（卡片 109×73）。
现在 `.studio-hud` 下把 `display:flex` / `display:grid` 补齐了。

**后端：`GET /api/gpu/status`**

- 走已有登录门禁（`/api/*` 全部需要登录），未登录不能触发 SSH 探测；
- 只回 `state / label / ssh / comfy / detail / age / cached`，**不回 host/port**；
- 服务端缓存 15 秒：每个开着的页面都在轮询，没缓存就会不停 SSH；
- 探测期间抢不到锁就回上一次结果（或 `checking`），绝不让请求排队：
  `_ssh` 连不上时要 20 秒，如果多个请求同时探测，gunicorn 的 8 个线程会被吃光；
- `?force=1` 供「点一下重测」，仍然后端串行。

前端 30 秒轮询，页面隐藏时不轮询，切回标签页立马补一次。

**实测**：

| 场景 | 结果 |
|---|---|
| 本地 1536/1280/1024/860/390/320 六个宽度 | 状态条均单行（高 40–44px），无子元素重叠、无文字被裁，右边缘与内容区对齐（差 0px） |
| 登录/未登录 × 管理员/普通用户 | 管理员（恒为会员）看不到「获取会员」；普通用户看得到 |
| 遮罩连点两次 | `aria-pressed` true→false，`body.nsfw-on` 同步，设置页开关同步为「开/关」 |
| 线上（真实 Chrome，管理员会话） | 灯 `ready`：「GPU 就绪」，title 「SSH 正常，ComfyUI 已就绪」；`api/gpu/status?force=1` 直读一致 |

**守住它的测试**：`tests/test_hud_status.py`（21 条）—— 结构、位置、不遮挡、灯色映射、
15 秒缓存只 SSH 一次、`force` 绕过缓存、抢不到锁时不排队、不泄露 host/port、遮罩单一状态源。

## VNCCS 姿势库（前端「动画库」）放在本机（2026-12-12）

以前列表和缩略图都从 AutoDL 的
`/root/ComfyUI/custom_nodes/ComfyUI_VNCCS_Utils/PoseLibrary` 拉：
GPU 关机时「动画库」打不开，缩略图还要逐张 `scp` 回本地缓存。

现在整库只有 15MB（314 个 `.webp`），直接常驻 VPS：

```
/srv/imggen/data/vnccs_poses/        # 真实路径 /var/lib/imggen/data/vnccs_poses
```

`app.py` 的行为：

- `VNCCS_LOCAL_LIB`（默认 `data/vnccs_poses`，可用环境变量覆盖）存在时，
  `/api/poses?platform=autodl` 直接扫描本地目录，不再 SSH；
- `/api/pose_thumb` 先读本地库，再读旧的 `data/pose_thumbs` 缓存，最后才回源；
- `/api/pose_import` 直接从本地库复制到 `data/ref_poses`，不再 `scp`；
- 本地目录为空时才退回 GPU，所以删掉目录仍能工作，只是恢复成旧行为。

GPU 上新增姿势后，用脚本同步：

```bash
/srv/imggen/scripts/sync_vnccs_poses.sh
systemctl restart imggen      # 后端列表缓存 5 分钟；想立刻看到就重启
```

脚本读 `data/autodl.json` 的 host/port，用 `data/.ssh/autodl_ed25519` 登录；
`rsync --delete` 保证本地和 GPU 一致（GPU 是唯一写入方）。

查看现状：

```bash
find /srv/imggen/data/vnccs_poses -name '*.webp' | wc -l   # 应为 314
du -sh /srv/imggen/data/vnccs_poses
```
