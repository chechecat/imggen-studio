# 社交登录（OAuth）配置

支持 GitHub 和 Google。**两者都是开关式**：`.env` 里没配 `client_id` / `client_secret`
时，登录页不渲染按钮，接口只返回 `oauth_error=not_configured`。所以可以先只开一个。

## 账号怎么处理

| 情况 | 行为 |
|---|---|
| 这个社交账号已经绑过 | 直接登录 |
| 邮箱已存在（本地账号） | **自动绑定**到那个账号，密码登录不受影响 |
| 邮箱不存在 | 新建账号，状态 `pending`，等管理员审批 |
| 账号状态 `blocked` | 拒绝登录 |

新建的账号**没有密码**：`users.password_hash` 写的是哨兵值 `!oauth-only`，
任何密码都登录不了（`authenticate()` 明确挡掉，避免 `check_password_hash`
拿到非法 hash 抛 500）。用户以后可以在「个人设置」里直接设置一个密码，
不需要旧密码。

## GitHub

1. 打开 <https://github.com/settings/developers> → **OAuth Apps** → **New OAuth App**
2. 填：
   - **Application name**：`艺术工坊`（随便）
   - **Homepage URL**：`https://artcat.uk`
   - **Authorization callback URL**：`https://artcat.uk/api/auth/oauth/github/callback`
3. 创建后点 **Generate a new client secret**
4. 记下 Client ID 和 secret

> 回调地址必须**一模一样**（含协议、结尾无斜杠），否则 GitHub 会报
> `redirect_uri_mismatch`，而且这个错误在 GitHub 侧抛出，本站看不到。

## Google

1. 打开 <https://console.cloud.google.com/apis/credentials>
2. 先配 **OAuth consent screen**：
   - User type 选 **External**
   - Scopes 只要 `openid`、`email`、`profile`（都是非敏感，不触发人工审核）
   - 发布状态：`Testing` 时只有测试用户能登录；要所有人可登录得 **Publish**
3. **Create credentials → OAuth client ID → Web application**
   - **Authorized redirect URIs**：`https://artcat.uk/api/auth/oauth/google/callback`
4. 记下 Client ID 和 secret

> [!WARNING]
> Google 的 API 服务条款禁止成人内容。虽然只申请 `email`/`profile` 不会触发人工审核，
> 但站点性质一旦被判定违规，同意屏幕可能被下架、项目可能被停。
> 这就是为什么 GitHub 是主推、Google 只是可选开关。

## 写进环境

`/srv/imggen/.env`：

```bash
OAUTH_BASE_URL=https://artcat.uk
GITHUB_CLIENT_ID=Ov23li...
GITHUB_CLIENT_SECRET=...
# Google 可选，不填就不显示按钮
GOOGLE_CLIENT_ID=...
GOOGLE_CLIENT_SECRET=...
```

`OAUTH_BASE_URL` 用于拼回调地址。**故意不从 `Host` 头取**：Host 是客户端可控的，
拿它拼 `redirect_uri` 等于让攻击者决定授权码发到哪。

改完：

```bash
systemctl restart imggen
curl -s https://artcat.uk/api/auth/public-config
# {"oauth_providers":["github"],"turnstile_site_key":"..."}
```

`oauth_providers` 里出现什么，登录页就画什么按钮。

## 安全设计

| 机制 | 挡什么 |
|---|---|
| `state` 存 DB + 同名 cookie，两边比对 | 登录 CSRF（把发起人自己的 callback 链接塞给受害者） |
| `state` 一次性消费，10 分钟过期 | 重放 |
| 邮箱必须 provider 验证过 | 在自己社交账号里填别人的邮箱来接管账号 |
| 回调地址来自配置而非请求头 | Host 头投毒 |
| 出错只回短码（`oauth_error=...`） | 第三方错误原文里可能带 token，不进 URL/日志 |

`/api/auth/oauth/` 前缀在 `_require_login` 里是放行的（本来就要在未登录时用），
所以这两个端点自带限流：`start` 20 次/分/IP，`callback` 30 次/分/IP。

## 错误码

前端在 `/login?oauth_error=<code>` 上把它们翻译成人话：

| code | 含义 |
|---|---|
| `not_configured` | 这个 provider 没配 client_id/secret |
| `state_mismatch` | state 或 cookie 对不上（多半是换了浏览器/标签页） |
| `state_expired` | state 已过期或已被用过 |
| `denied` | 用户在 provider 页面点了取消 |
| `provider_error` | 换 token / 取用户信息失败（详见服务端日志 `oauth <provider> profile fetch failed`） |
| `blocked` | 账号被停用 |
| `email_invalid` | 拿到的邮箱不能建账号 |
| `too_many` | 触发限流 |

## 测试

`tests/test_oauth.py`（24 项）覆盖了配置开关、state 一次性与绑浏览器、
邮箱验证要求、绑定不重复建号、blocked 拒绝、哨兵密码不能登录等。
第三方 HTTP 全部被 mock，不联网。
