# imggen-studio 用户管理系统设计

日期：2026-12-06  
状态：待实现

## 1. 目标

给 imggen-studio 增加一套内置用户系统，让运营方可以公开注册、审核用户、分配积分，并让每个用户拥有独立的任务、生成结果和私有素材。

第一版要解决的是“谁能用、能用多少、能看到什么”，不解决支付和邮件基础设施。

## 2. 范围

### 做

- 邮箱 + 密码注册、登录、退出
- 邀请码注册直接激活；无邀请码进入待审核
- 管理员审批、拒绝、封禁、解封
- 管理员手动充值/扣减积分
- 积分预扣、成功结算、系统失败积分返还（不涉及现金退款）
- 任务、结果、历史、收藏按用户隔离
- 头像库、姿势库、服装库、提示词库支持公开/私有
- 管理后台：用户、审核、额度、邀请码、基础统计

### 不做

- 在线支付/订单
- 邮件发送、邮箱验证、找回密码（第一版由管理员重置）
- OAuth / 2FA
- 对外开放 API Key
- 多机分布式 session

## 3. 架构

- Flask 单文件应用继续使用
- 新增 SQLite 数据库：`data/app.db`
- 现有 `data/jobs.json` 保留，任务记录增加 `owner_id`
- 认证：服务端 session，登录后写 `session` 表；Cookie 只保存随机 token
- 权限：`login_required` / `admin_required` 装饰器
- 前端：登录/注册页面、管理员视图、401 统一跳转
- 现有 Nginx Basic Auth 可以保留作为外层保护，但不能替代用户登录

## 4. 数据模型

### users

| 字段 | 说明 |
|---|---|
| id | 自增主键 |
| email | 唯一，登录账号，统一转小写 |
| password_hash | `werkzeug.security.generate_password_hash` |
| display_name | 昵称 |
| role | `admin` / `user` |
| status | `pending` / `active` / `blocked` |
| credits | 当前积分余额，整数 |
| created_at | 注册时间 |
| approved_at | 审核通过时间 |
| approved_by | 审核管理员 id |

### sessions

| 字段 | 说明 |
|---|---|
| id | 自增主键 |
| user_id | 外键 |
| token_hash | session token 的哈希，不存明文 |
| expires_at | 过期时间，默认 30 天 |
| ip / user_agent | 审计用 |
| created_at | 创建时间 |

### invites

| 字段 | 说明 |
|---|---|
| code | 邀请码，唯一 |
| created_by | 管理员 id |
| uses_left | 剩余次数 |
| expires_at | 过期时间 |
| created_at | 创建时间 |

### credit_ledger

| 字段 | 说明 |
|---|---|
| id | 自增主键 |
| user_id | 用户 id |
| delta | 正数充值，负数扣费 |
| balance_after | 变更后余额 |
| reason | `signup` / `admin` / `job_reserve` / `job_settle` / `job_refund` |
| job_id | 关联任务，可空 |
| created_at | 时间 |

### jobs.json

每条任务增加：

- `owner_id`：所属用户 id
- 旧任务迁移时统一归到初始管理员

### 素材元数据

头像、姿势、服装、提示词现有元数据增加：

- `owner_id`：`null` 表示公开/内置
- `visibility`：`public` / `private`

规则：

- 内置素材：`owner_id = null`，`visibility = public`
- 用户上传：`owner_id = 用户 id`，`visibility = private`
- 管理员可把用户素材改为公开
- 普通用户只能看到 `public` + 自己的 `private`

## 5. 核心流程

### 注册

输入：邮箱、密码、昵称、可选邀请码。

- 邮箱归一化并校验格式
- 密码最少 8 位
- 有效邀请码：创建 `active` 用户，扣减邀请码次数
- 无邀请码：创建 `pending` 用户，可登录但不能生成
- 新用户默认 0 积分；邀请码可在创建时配置赠送积分，第一版由管理员手动充值
- 同一邮箱重复注册返回通用错误，避免枚举

### 登录 / 退出

- 登录成功创建 session token，写 `sessions`
- Cookie：`HttpOnly`、`SameSite=Lax`，HTTPS 下加 `Secure`
- 退出删除当前 session
- 封禁用户时删除其全部 session
- 修改密码时删除其他 session

### 生成扣费

1. 检查用户 `active`
2. 计算预计费用：图片按张、视频按秒
3. 余额不足直接拒绝
4. 事务内扣减余额并写 `job_reserve`
5. 任务写入 `owner_id`
6. 成功：写 `job_settle`（不再扣钱，只记录结算）
7. 系统执行失败：返还预扣积分并写 `job_refund`；用户主动取消或内容违规不返还

费用规则放在配置常量中：

```python
CREDIT_COST_IMAGE = 1       # 每张图
CREDIT_COST_VIDEO_SECOND = 5
```

第一版不允许负数余额。

### 数据隔离

- `GET /api/jobs` 只返回当前用户任务；管理员可传 `all=1`
- 结果文件访问前校验任务所属用户
- 历史、收藏、最近生成、队列都按用户过滤
- 素材列表返回 `public` + 自己的 `private`
- 管理员可查看全部素材和任务

## 6. 管理后台

页面入口：`/admin` 或前端 `data-view="admin"`，仅管理员可见。

第一版功能：

- 用户列表：邮箱、昵称、角色、状态、余额、注册时间
- 待审核：通过 / 拒绝
- 用户操作：封禁、解封、重置密码、加积分、扣积分
- 邀请码：生成、查看剩余次数、作废
- 任务记录：按用户筛选
- 统计：用户数、今日生成数、积分消耗

## 7. API 草案

### 认证

```text
POST /api/auth/register
POST /api/auth/login
POST /api/auth/logout
GET  /api/auth/me
```

### 管理员

```text
GET  /api/admin/users
POST /api/admin/users/<id>/approve
POST /api/admin/users/<id>/block
POST /api/admin/users/<id>/unblock
POST /api/admin/users/<id>/credits
POST /api/admin/users/<id>/reset-password
GET  /api/admin/invites
POST /api/admin/invites
POST /api/admin/invites/<code>/revoke
GET  /api/admin/stats
```

### 素材

现有接口增加可见性过滤，不新增平行接口。

## 8. 前端改动

- 新增登录/注册页面，未登录时显示
- 顶部或侧栏显示当前用户、余额、退出
- 401 时跳回登录页
- 管理员账号显示「管理后台」入口
- 生成按钮在 `pending`、`blocked`、余额不足时禁用并提示
- 素材库区分「公开」/「我的」

## 8.5 退款说明

本系统第一版不包含支付、订单或现金退款能力。

- 用户购买/充值发生在系统之外，由运营方自行处理
- 系统只维护积分余额
- 「返还」仅指系统执行失败时把预扣积分退回账户
- 用户主动取消、内容违规、模型拒答等情况不返还积分

## 9. 安全与部署

- **公开注册必须使用 HTTPS**；HTTP 下不启用注册
- 密码使用 scrypt/pbkdf2 哈希
- 初始管理员通过环境变量创建：
  - `ADMIN_EMAIL`
  - `ADMIN_PASSWORD`
- 登录/注册/生成接口限流
- POST 请求加 CSRF token
- 管理员操作写审计日志
- 不记录明文密码、session token
- 错误信息不暴露邮箱是否存在
- 备份 `data/app.db`、`data/jobs.json` 和相关数据目录

## 10. 迁移

1. 启动时创建 `data/app.db` 和表
2. 若没有管理员，读取环境变量创建初始管理员
3. 旧 `jobs.json` 中缺少 `owner_id` 的任务归到管理员
4. 旧素材元数据缺少 `owner_id` 视为公开
5. 迁移前备份数据库、jobs.json、素材元数据

## 11. 测试与验收

### 自动化测试

- 注册：邀请码激活 / 无邀请码 pending
- 登录：正确密码、错误密码、封禁用户
- 权限：普通用户不能访问管理员接口
- 隔离：用户 A 看不到 B 的任务、历史、私有素材
- 积分：余额不足拒绝；系统失败任务返还积分；用户取消不返还；并发提交不超扣
- 素材：公开可见，私有仅本人和管理员可见

### 手工验收

- 管理员能审批、封禁、充值
- 新用户默认 pending，不能生成
- 用户只能看到自己的结果和私有素材
- 系统失败任务积分返还
- 退出/封禁后旧 session 失效

## 12. 实施顺序

1. SQLite 表 + 密码哈希 + 注册/登录/退出
2. 管理员审批/封禁/充值 + 管理页面
3. 任务与结果按 `owner_id` 隔离
4. 素材公开/私有
5. 积分预扣、结算、返还
6. 迁移脚本、测试、部署文档

## 13. 风险

- 公开注册 + 无审查生图会带来滥用和合规风险，必须配合审核、额度和日志
- 现有 `app.py` 是单文件大文件，用户系统会增加复杂度；应把认证/积分相关函数集中成独立区块
- 没有 HTTPS 时不能上线公开注册
- 邮件服务缺失时无法自助找回密码，第一版由管理员重置
