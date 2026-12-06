# 艺术工坊 · imggen-studio

一个自托管的 AI 图片 / 视频创作工作台：Flask 单文件后端 + 原生 JavaScript 前端，把生成队列、素材库、提示词库和历史记录放在同一个页面里，后端转发任务到 AutoDL 上的 ComfyUI。

> 这是一个成人内容（NSFW）可用的工具。仓库只包含运行代码，不包含任何用户数据、生成结果或提示词内容；使用时请自行准备素材并遵守所在地区的法律法规。

在线预览（只展示界面，生成与数据接口需要自建后端）：<https://linqiyuan.github.io/imggen-studio/>

## 功能

- 五种创作模式：智能换衣、智能换脸、智能姿势、自由组合、图生视频
- 头像库、姿势库、服装库、提示词库
- 生成队列与排队位置调整
- 任务历史、收藏、结果灯箱（缩放 / 拖动 / 左右切换）
- 成人内容开关与遮罩（个人设置内控制）
- ComfyUI / AutoDL 任务转发，支持图片和视频生成

## 技术栈

- 后端：Python 3.10+、Flask、Pillow
- 前端：原生 HTML / CSS / JavaScript（无构建步骤）
- 存储：JSON 文件 + 本地目录，SQLite 保存服装搭配
- 生成端：ComfyUI（AutoDL 实例）

## 快速开始

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 可选：配置 AutoDL 实例（也可以在前端设置里填写）
export AUTODL_HOST=your-instance.example.com
export AUTODL_PORT=39085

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
| `AUTODL_HOST` | AutoDL 实例 SSH 地址 |
| `AUTODL_PORT` | AutoDL 实例 SSH 端口 |
| `SSH_KEY` | SSH 私钥路径，默认 `~/.ssh/id_ed25519` |
| `AUTODL_TOKEN_FILE` | AutoDL API Token 文件，默认 `data/autodl_token` |
| `HF_TOKEN_FILE` | 本机 Hugging Face Token 文件，默认 `data/hf_token` |
| `HF_TOKEN_REMOTE` | 远端实例上的 HF Token 路径，默认 `~/.hf_token` |
| `HF_BUCKET` | 可选，Hugging Face 桶地址（`hf://buckets/<user>/<bucket>`），用于大文件中转 |

ComfyUI 默认地址为 `127.0.0.1:8188`，可在 `app.py` 顶部的路径常量中调整。远端工作目录、Python 路径和启动脚本同样在 `app.py` 顶部集中定义。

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

仓库不包含 SSH 私钥、AutoDL Token 或 Hugging Face Token。密钥路径通过环境变量配置（见上表），需要自行创建对应文件，并建议设置为仅 owner 可读：

```bash
chmod 600 ~/.ssh/id_ed25519 data/autodl_token data/hf_token
```

## 说明

- 前端不依赖构建工具，修改 `static/index.html` 后刷新即可。
- `data/prompts/*.txt` 等信息由使用者自行导入，仓库不附带。
- 公开部署前请自行加认证（示例见 `DEPLOYMENT.md`），不要把管理接口直接暴露到公网。
