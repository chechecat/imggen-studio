# 艺术工坊 · imggen-studio

一个自托管的 AI 图片 / 视频创作工作台：Flask 单文件后端 + 原生 JavaScript 前端，把生成队列、素材库、提示词库和历史记录放在同一个页面里，后端把任务转发到自建的 GPU / ComfyUI 服务器。

> 这是一个成人内容（NSFW）可用的工具。仓库只包含运行代码，不包含任何用户数据、生成结果或提示词内容；使用时请自行准备素材并遵守所在地区的法律法规。

在线预览（只展示界面，生成与数据接口需要自建后端）：<https://chechecat.github.io/imggen-studio/>

## 界面截图

| 创作工作台 | 图生视频 |
|---|---|
| ![创作工作台](screenshots/workbench.jpg) | ![图生视频](screenshots/i2v.jpg) |
| **头像库** | **姿势库** |
| ![头像库](screenshots/avatars.jpg) | ![姿势库](screenshots/poses.jpg) |
| **服装库** | **提示词库** |
| ![服装库](screenshots/costumes.jpg) | ![提示词库](screenshots/prompts.jpg) |
| **生成记录** | **个人设置** |
| ![生成记录](screenshots/history.jpg) | ![个人设置](screenshots/settings.jpg) |
| **登录 / 注册** | **管理后台** |
| ![登录](screenshots/login.jpg) | ![管理后台](screenshots/admin.jpg) |

截图来自 GitHub Pages 演示页，使用 CC0 示例素材。

## 功能

- 五种创作模式：智能换衣、智能换脸、智能姿势、自由组合、图生视频
- 头像库、姿势库、服装库、提示词库
- 生成队列与排队位置调整
- 任务历史、收藏、结果灯箱（缩放 / 拖动 / 左右切换）
- 成人内容开关与遮罩（个人设置内控制）
- 后端任务转发（ComfyUI），支持图片和视频生成

## 技术栈

- 后端：Python 3.10+、Flask、Pillow
- 前端：原生 HTML / CSS / JavaScript（无构建步骤）
- 存储：JSON 文件 + 本地目录，SQLite 保存服装搭配
- 生成端：ComfyUI（自建 GPU / Linux 服务器）

## 快速开始

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 可选：配置后端服务器（也可以在前端设置里填写）
export BACKEND_HOST=your-server.example.com
export BACKEND_PORT=22

python app.py
```

默认只监听 `127.0.0.1:18700`，浏览器打开 <http://127.0.0.1:18700/>。

首次运行会在项目目录下自动创建：

```text
data/            提示词、素材库、任务元数据
out/             生成结果
tmp/             临时文件
```

## 配置

| 环境变量 | 说明 |
|---|---|
| `BACKEND_HOST` | 后端服务器 SSH 地址 |
| `BACKEND_PORT` | 后端服务器 SSH 端口 |
| `SSH_KEY` | SSH 私钥路径，默认 `~/.ssh/id_ed25519` |
| `BACKEND_TOKEN_FILE` | 后端 API Token 文件，默认 `data/backend_token` |
| `HF_TOKEN_FILE` | 本机 Hugging Face Token 文件，默认 `data/hf_token` |
| `HF_TOKEN_REMOTE` | 远端实例上的 HF Token 路径，默认 `~/.hf_token` |
| `HF_BUCKET` | 可选，Hugging Face 桶地址（`hf://buckets/<user>/<bucket>`），用于大文件中转 |

ComfyUI 默认地址为 `127.0.0.1:8188`，可在 `app.py` 顶部的路径常量中调整。远端工作目录、Python 路径和启动脚本同样在 `app.py` 顶部集中定义。

## 硬件要求

推理全部在 ComfyUI 后端完成，Flask 本身很轻。**不要求一定是远程服务器**：只要本机 GPU 满足要求，也可以把 ComfyUI 和 Flask 装在同一台机器上。

| 场景 | 显存 | 系统内存 | 磁盘 | 说明 |
|---|---:|---:|---:|---|
| 仅生图 | 最低 16GB，建议 24GB | 32GB | 60GB+ | Noct / ChatR + qwen3vl 8B 文本编码器 |
| 生图 + MiniMax H3 视频 | 24GB 起，32GB+ 更稳 | 64GB 建议 | 120GB+ | 4090 / 3090 24GB 可跑，需 CPU / 内存卸载 |
| 只做素材库、队列管理 | 无 GPU | 8GB | 10GB | 无卡模式不能出图 |

- GPU 需要 NVIDIA + CUDA；当前 int8 / convrot 路径不适配 Apple Silicon 或 AMD。
- 当前生产环境是 RTX 4090D 24GB，图片和 MiniMax H3 共用；24GB 是最低可用档。
- 模型占用：生图约 31GB，MiniMax H3 约 34GB，另需 ComfyUI、Python 环境和输出空间。
- 磁盘建议 SSD；65GB 的数据盘对“生图 + 视频”双模型偏紧，建议 100GB 以上。
- 系统：Linux 最稳；Windows 建议 WSL2，并把 Flask 和 ComfyUI 都放在 WSL2 里；原生 Windows 需要 OpenSSH Server，并调整代码里的 `root@` 用户。
- 无卡模式只能管理实例和文件，不能生成。

### 本地部署

如果本机显卡满足上表，可以直接本机部署：

1. 本机安装 NVIDIA 驱动、CUDA、ComfyUI。
2. 按下面「后端接入」把模型放到本机 ComfyUI 的 `models/`。
3. 本机安装并启动 SSH Server——当前版本通过 SSH 调后端，不直连 ComfyUI。
4. 设置 `BACKEND_HOST=127.0.0.1`、`BACKEND_PORT=22`，`SSH_KEY` 指向本机私钥。
5. 确保 `root@127.0.0.1` 或你改过的 SSH 用户可以登录，然后启动 Flask。

如果不想在本机开 SSH，需要把 `app.py` 里的 `_ssh` / `scp` 调用改成直接访问 `http://127.0.0.1:8188`；当前版本没有内置这种本地直连模式。

## 用户系统

公开注册需要 HTTPS；HTTP 下不要开放注册。

首次启动前设置管理员：

```bash
export ADMIN_EMAIL=admin@example.com
export ADMIN_PASSWORD='change-me-please'
```

启动后：

- 邮箱 + 密码注册；带有效邀请码直接激活，否则为 `pending`
- 管理员在「管理后台」审批、封禁、充值积分、生成邀请码，并逐用户开通/关闭 18+ 权限
- 未开通 18+ 的用户，个人设置里的成人开关不可用；开通后需要在服务端 session 里解锁
- 提示词、姿势和保存的服装/套装由服务端按 18+ 权限过滤；前端 localStorage 不能绕过
- 生成前预扣积分；系统执行失败自动返还，用户取消或内容违规不返还
- 本系统不包含支付、订单或现金退款

迁移旧任务和素材（先备份）：

```bash
export ADMIN_EMAIL=admin@example.com
export ADMIN_PASSWORD='change-me-please'
python scripts/migrate_user_data.py
```

普通用户只能看到自己的任务、结果、历史、收藏和私有素材；内置素材公开。

## 后端接入

推理由 ComfyUI 完成，Flask 通过 SSH 管理后端。后端可以在另一台机器，也可以和 Flask 在同一台本机；区别只在 `BACKEND_HOST`。Flask 只负责任务队列、素材库、提示词和结果转发。

### 1. 后端需要具备什么

- 一台 Linux GPU 服务器，能通过 SSH 登录
- Python 环境：默认使用 `/root/miniconda3/bin/python`
- ComfyUI 目录：默认 `/root/ComfyUI`
- 启动脚本：默认 `/root/start_comfy.sh`，用于在 ComfyUI 未启动时拉起服务
- VNCCS 姿势节点：`/root/ComfyUI/custom_nodes/ComfyUI_VNCCS_Utils`
- 姿势技能目录：默认 `/root/pose-skill`

这些路径都集中在 `app.py` 顶部，如果服务器目录不同，改常量即可：

```python
AUTODL_PY = "/root/miniconda3/bin/python"
AUTODL_START = "/root/start_comfy.sh"
AUTODL_COMFY = "/root/ComfyUI"
AUTODL_VNCCS_LIB = "/root/ComfyUI/custom_nodes/ComfyUI_VNCCS_Utils/PoseLibrary"
POSE_SKILL = "/root/pose-skill"
```

### 2. ComfyUI 启动脚本

`/root/start_comfy.sh` 需要做到“已经在跑就退出，没在跑就启动”，示例：

```bash
#!/usr/bin/env bash
set -e
if pgrep -f 'ComfyUI/main.py' >/dev/null 2>&1; then exit 0; fi
cd /root/ComfyUI
nohup /root/miniconda3/bin/python main.py \
  --listen 127.0.0.1 --port 8188 \
  > /root/comfyui.log 2>&1 &
```

应用会在任务提交前检查 `http://127.0.0.1:8188/system_stats`，不可用时执行这个脚本。

### 3. 生图模型

图片路线默认需要以下文件（放在 ComfyUI 的 `models/` 下）：

| 用途 | 远端路径 |
|---|---|
| 生图底模 Noct | `diffusion_models/NoctQ_V4_int8_convrot.safetensors` |
| 生图底模 ChatR | `diffusion_models/qwen-image-2.1-step90000-INT8-ConvRot-comfy.safetensors` |
| 文本编码器 | `text_encoders/qwen3vl_8b_int8_convrot.safetensors` |
| VAE | `vae/qwen_image_2.1_vae_bf16.safetensors` |
| 默认 NSFW LoRA | `loras/qwen2_1-femaledVaginus-nsfw-v1.3-fine.safetensors` |
| 改图 LoRA | `loras/qwen21-nsfw-image-edit.safetensors` |
| 姿势 LoRA | `loras/VNCCS_QI2_PoseStudioV1.1.safetensors` |

如果文件名不同，在 `app.py` 的 `QWEN_MODELS`、`MODEL_FILES` 和 `LORA_PRESETS` 中调整。

### 4. 视频模型（可选）

当前前端只暴露 MiniMax H3。需要：

| 内容 | 远端路径 |
|---|---|
| MiniMax 主模型 / 文本编码器 | `/root/autodl-tmp/minimax-h3-trial/` |
| MiniMax VAE / 视频 LoRA | `/root/autodl-fs/bench-i2v-20261205/sulphur/models/` |
| 视频 worker | `/root/autodl-fs/tools/run_sulphur_i2v.py` |
| 隔离 ComfyUI | `127.0.0.1:8189` |

视频路线依赖 `run_sulphur_i2v.py` 和它使用的 Python 环境；不使用视频模式时可以忽略，生图不受影响。TurboWan / 旧 Wan 2.2 已不在当前配置中。

### 5. Web 服务器配置

在运行 Flask 的机器上准备 SSH 私钥，并设置：

```bash
export BACKEND_HOST=your-backend.example.com
export BACKEND_PORT=22
export SSH_KEY=/root/.ssh/id_ed25519
```

可选：

```bash
# 有后端 API Token 时，支持从系统设置里远程关机
export BACKEND_TOKEN_FILE=/root/imggen-studio/data/backend_token

# 大文件走 Hugging Face 桶中转时使用
export HF_BUCKET=hf://buckets/<user>/<bucket>
export HF_TOKEN_FILE=/root/imggen-studio/data/hf_token
export HF_TOKEN_REMOTE=~/.hf_token
```

也可以在前端「个人设置」里填写后端地址和端口；后端地址会保存在 `data/autodl.json`。

### 6. 验证是否接通

```bash
# 1. 后端 ComfyUI 是否正常
ssh -i ~/.ssh/id_ed25519 -p 22 root@your-backend.example.com \
  'curl -s http://127.0.0.1:8188/system_stats | head -c 120'

# 2. 应用是否能通过 SSH 检查后端
curl -s http://127.0.0.1:18700/api/autodl/status
```

返回 `"ssh": true`、`"comfy": true` 就说明后端已接通。然后打开工作台提交一张图测试。

### 7. 常见问题

| 现象 | 检查 |
|---|---|
| `ssh: false` | `BACKEND_HOST` / `BACKEND_PORT` 是否正确，私钥是否 600，后端是否允许 root SSH |
| `comfy: false` | 远端 ComfyUI 是否在 8188，`/root/start_comfy.sh` 是否能启动 |
| 找不到模型 | 文件名和目录是否与上表一致，或修改 `app.py` 常量 |
| 视频失败 | MiniMax 的 worker、8189 隔离 ComfyUI 和模型文件是否存在 |
| 大文件传输慢 | 配置 `HF_BUCKET` 和 `HF_TOKEN_FILE`，否则会回退到直连 scp |

> 后端密钥、Token 不要提交到仓库；SSH 私钥建议权限 `600`。如果不使用远程关机，可以不配置 `BACKEND_TOKEN_FILE`。

## 目录结构

```text
app.py                 Flask 单文件后端
static/index.html      整个前端（内嵌样式与脚本）
requirements.txt       Python 依赖
DEPLOYMENT.md          部署示例（systemd + Nginx）
```

## 示例素材

`static/index.html` 内嵌的服装示例图由项目作者使用 AI 生成，仅用于界面演示；仓库不包含任何用户上传的照片或生成结果。

GitHub Pages 预览页额外使用了 8 张 CC0 公共领域照片作为「生成结果 / 最近生成」示例，来源和授权见 [`docs/samples/ATTRIBUTION.md`](docs/samples/ATTRIBUTION.md)。

## 相关项目与数据来源

姿势 / 头像目录与参考图来自以下项目。本仓库只保留链接，不复制其中的图片；图片授权以各项目说明为准：

- [Arekejoker/qwen21-nsfw-pose-skill](https://github.com/Arekejoker/qwen21-nsfw-pose-skill)：Apache-2.0（仅覆盖代码与文档；第三方姿势图片版权归原作者）
- [anhao/ai-pose-gallery-zh](https://github.com/anhao/ai-pose-gallery-zh)：MIT（仅覆盖源代码；`img/`、`data/` 不适用 MIT）
- [AI Pose Gallery](https://ai-pose-gallery.anhao.app/)：在线姿势参考图库

## 密钥

仓库不包含 SSH 私钥、后端 API Token 或 Hugging Face Token。密钥路径通过环境变量配置（见上表），需要自行创建对应文件，并建议设置为仅 owner 可读：

```bash
chmod 600 ~/.ssh/id_ed25519 data/backend_token data/hf_token
```

## 说明

- 前端不依赖构建工具，修改 `static/index.html` 后刷新即可。
- `data/prompts/*.txt` 等信息由使用者自行导入，仓库不附带。
- 公开部署前请自行加认证（示例见 `DEPLOYMENT.md`），不要把管理接口直接暴露到公网。
