#!/usr/bin/env python3
"""极简出图服务：Flask 单文件，调度远端 GPU 实例跑 qwen21-nsfw-pose 四条路线。

路线：t2i（纯提示词）/ edit（保脸改图）/ pose（姿势迁移）/ vnccs（姿势库）。
只接受 running 的实例；任务串行执行；状态放内存，重启即丢，结果图留在 out/。
"""
from __future__ import annotations

import concurrent.futures
import atexit
import contextlib
import hashlib
import io
import json
import os
import random
import re
import shlex
import shutil
import sqlite3
import tarfile
import tempfile
import time
import subprocess
import threading
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path

from flask import Flask, Response, abort, g, jsonify, request, send_file, send_from_directory
from werkzeug.security import safe_join

import account_mail
from user_system import (SESSION_COOKIE, UserStore, adult_access_for, can_access_job,
                         can_remove_watermark, client_ip, create_admin_blueprint,
                         create_auth_blueprint, csrf_required, job_credit_cost, material_visible,
                         oauth_enabled_providers)
from nowpay import ImageQuotaStore, NowPayClient, NowPayError, PointsTopUpStore, REQUEST_ID as NOWPAY_REQUEST_ID
from watermark import STILL_IMAGE_FORMATS, WATERMARK_VERSION, add_watermark

try:  # 输入图传输前压缩（Pillow 缺失时自动跳过）
    from PIL import Image, ImageOps
except Exception:  # noqa: BLE001
    Image = None
    ImageOps = None

APP_DIR = Path(__file__).resolve().parent
OUT_DIR = APP_DIR / "out"
OUT_THUMB_DIR = APP_DIR / "data" / "out_thumbs"
TMP_DIR = APP_DIR / "tmp"
for _d in (OUT_DIR, TMP_DIR, OUT_THUMB_DIR):
    _d.mkdir(parents=True, exist_ok=True)

VAST = "/root/venv/bin/vastai"
SSH_KEY = os.environ.get("SSH_KEY", str(Path.home() / ".ssh" / "id_ed25519"))

# SSH 连接复用：把 prepare/upload/fetch 里的多次握手合并成一次。
# 实测跨境 RackNerd→AutoDL 单次握手 3.7–4.6 秒，一个任务要建 3 次以上连接。
# 默认放在应用目录下：服务以 imggen 用户跑，/root/.ssh 它写不进去。
# 踩过一次：目录是 root 0700，_ssh_mux_opts 建不了 socket 就静默返回空参数，
# 多路复用整个失效，每次 SSH 都重握手 3 秒 —— 一个任务十几次调用，白烧十几秒。
SSH_MUX_DIR = Path(os.environ.get("SSH_MUX_DIR") or (APP_DIR / ".ssh-mux"))
SSH_MUX = os.environ.get("SSH_MUX", "1") != "0"
SSH_MUX_PERSIST = os.environ.get("SSH_MUX_PERSIST", "3600")


def _ssh_mux_opts(suffix: str = "") -> list[str]:
    """返回 ControlMaster 相关参数；关闭复用或目录不可写时返回空列表。

    suffix 用于让并行分片各自的连接不互相复用（复用会把并行流量挤进同一条 TCP）。
    """
    if not SSH_MUX:
        return []
    global SSH_MUX_DIR
    try:
        SSH_MUX_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(SSH_MUX_DIR, 0o700)
    except OSError:
        # 配错目录不该让复用静默失效（那正是慢的原因），退回自己可写的临时目录。
        # os.getuid 在 Windows 上没有（本机开发会跑测试），取不到就用 0。
        who = getattr(os, "getuid", lambda: 0)()
        fallback = Path(tempfile.gettempdir()) / f"imggen-mux-{who}"
        try:
            fallback.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(fallback, 0o700)
            SSH_MUX_DIR = fallback
        except OSError:
            return []
    name = "%C" if not suffix else f"%C-{suffix}"
    return [
        "-o", "ControlMaster=auto",
        "-o", f"ControlPath={SSH_MUX_DIR}/{name}",
        "-o", f"ControlPersist={SSH_MUX_PERSIST}",
    ]


def _ssh_close_masters() -> None:
    """关闭并清理所有复用连接（服务停止/任务异常后调用）。"""
    if not SSH_MUX_DIR.is_dir():
        return
    for sock in SSH_MUX_DIR.iterdir():
        try:
            subprocess.run(
                ["ssh", "-O", "exit", "-o", f"ControlPath={sock}", "localhost"],
                capture_output=True, text=True, timeout=5,
            )
        except Exception:  # noqa: BLE001
            pass
        try:
            sock.unlink(missing_ok=True)
        except OSError:
            pass
POSE_SKILL = "/root/pose-skill"
REMOTE_PY = "/venv/main/bin/python"
REMOTE_COMFY = "/workspace/ComfyUI"
REMOTE_VNCCS_LIB = "/workspace/ComfyUI/custom_nodes/ComfyUI_VNCCS_Utils/PoseLibrary"
POSE_LIB = Path("/root/pose-skill/pose_library")
POSE_LABELS_FILE = APP_DIR / "pose_labels.json"
POSE_THUMBS = APP_DIR / "data" / "pose_thumbs"
# VNCCS 姿势库（前端「动画库」）常驻本机：列表、缩略图、选取都不再依赖 GPU 在线。
VNCCS_LOCAL_LIB = Path(
    os.environ.get("VNCCS_LOCAL_LIB") or (APP_DIR / "data" / "vnccs_poses")
)
PROMPT_DIR = APP_DIR / "data" / "prompts"
PROMPT_META_FILE = APP_DIR / "data" / "prompt_meta.json"
PROMPT_EXAMPLE_DIR = APP_DIR / "data" / "prompts" / "examples"
PROMPT_EXAMPLE_SOURCE_DIR = APP_DIR / "data" / "prompts" / "examples_source"
PROMPT_META_LOCK = threading.Lock()
REF_POSE_DIR = APP_DIR / "data" / "ref_poses"
REF_COSTUME_DIR = APP_DIR / "data" / "ref_costumes"
COSTUME_META_FILE = REF_COSTUME_DIR / "metadata.json"
COSTUME_OUTFIT_DB = REF_COSTUME_DIR / "outfits.sqlite3"
COSTUME_META_LOCK = threading.Lock()
REF_POSE_THUMB_DIR = APP_DIR / "data" / "ref_pose_thumbs"
REF_PORTRAIT_DIR = APP_DIR / "data" / "ref_portraits"
POSE_META_FILE = APP_DIR / "data" / "pose_zh.json"
POSE_PEOPLE_FILE = POSE_META_FILE.with_name("pose_people.json")
POSE_PEOPLE_LOCK = threading.Lock()
PORTRAIT_META_FILE = APP_DIR / "data" / "portrait_zh.json"
AUTODL_POSELIB_DIR = "/root/ComfyUI/custom_nodes/ComfyUI_VNCCS_Utils/PoseLibrary"
LORA = "qwen2_1-femaledVaginus-nsfw-v1.3-fine.safetensors"
# LoRA 显示名不与文件名挂钩：文件名要匹配远端磁盘（不能改），
# 但对用户展示的名字可以中性化。用「功能 + 版本」描述，
# 不写具体内容指向，也不写推广名。
TURBO_IMAGE_LORA = "chatrlabs-omni-turbo-4step-fp32.safetensors"
LORA_PRESETS = [
    {"file": LORA,
     "label": "人像 v1.3 · 标准", "strength": 1.0, "cfg": 2.5,
     "width": 1184, "height": 1776, "steps": 20},
    {"file": "qwen2_1-femaledVaginus-nsfw-v1_3-fine_L22-31.safetensors", "manual": False,
     "label": "人像 v1.3 · 轻量 L22-31", "strength": 1.0, "cfg": 2.5,
     "width": 1184, "height": 1776, "steps": 20},
    {"file": "thesealpacas-nsfw-v2.safetensors", "manual": False,
     "label": "人像 v2 · 风格脸", "strength": 0.8, "cfg": 4.0,
     "width": 1152, "height": 1728, "steps": 20},
    {"file": "Qwen21-Cameltoe.safetensors", "manual": False,
     "label": "细节 v1 · 触发词 cameltoe", "strength": 0.8, "cfg": 2.5,
     "width": 1184, "height": 1776, "steps": 20},
    {"file": "qwen21-nsfw-image-edit.safetensors", "manual": False,
     "label": "图像编辑 v1（改图用）", "strength": 0.8, "cfg": 2.5,
     "width": 1184, "height": 1776, "steps": 20},
    {"file": TURBO_IMAGE_LORA,
     "label": "加速 4 步（仅人像 B）", "strength": 1.0, "cfg": 1.0,
     "width": 1184, "height": 1776, "steps": 4, "sampler": "euler", "scheduler": "simple",
     "model": "chatr"},
    {"file": "chatrlabs-omni-turbo-8step-fp32.safetensors", "manual": False,
     "label": "加速 8 步（仅人像 B）", "strength": 1.0, "cfg": 1.0,
     "width": 1184, "height": 1776, "steps": 8, "sampler": "euler", "scheduler": "simple",
     "model": "chatr"},
]
QWEN_MODELS = {
    "noct": ("人像 A（默认）", "NoctQ_V4_int8_convrot.safetensors"),
    "chatr": ("人像 B", "qwen-image-2.1-step90000-INT8-ConvRot-comfy.safetensors"),
}
MODEL_ALIASES = {"qwen": "noct"}
DEFAULT_STEPS, DEFAULT_CFG = 20, 2.5
COMPOSE_IDENTITY_CFG = 2.5
COMPOSE_BOTH_NEGATIVE_CFG = 2.5
DEFAULT_W, DEFAULT_H = 1184, 1776
TIMEOUT = 900
# 路线③完成后可选的内容改写（第二段用②的 Edit LoRA，比直接改③提示词可靠）
POSE_CONTENT_PRESETS = {
    "naked": "nude, naked, no clothes",
    "underwear": "wearing underwear",
    "lingerie": "wearing lace lingerie",
    "swimsuit": "wearing a swimsuit",
    "formal": "wearing a formal suit",
}

STUDIO_RATIOS = {
    "original": (None, None),
    "3:4": (1152, 1536),
    "1:1": (1024, 1024),
    "4:3": (1536, 1152),
    "9:16": (864, 1536),
    "16:9": (1536, 864),
}
MINIMAX_VIDEO_STEPS = {"448p": (3,), "544p": (4, 8)}
VIDEO_SIZES = {
    "448p": {"landscape": (800, 448), "portrait": (448, 800), "square": (576, 576)},
    "544p": {"landscape": (960, 544), "portrait": (544, 960), "square": (704, 704)},
}
MINIMAX_VIDEO_FPS = 24
MINIMAX_VIDEO_CFG = 1.0
MINIMAX_REMOTE_PY = "/root/.venvs/artcat-minimax/bin/python"
MINIMAX_REMOTE_WORKER = "/root/autodl-fs/tools/run_sulphur_i2v.py"


FACESWAP_PROMPT = """[Task]
Head swap: replace the entire head of the person in Image 1 with the entire head of the person in Image 2.

[Image 1 - target]
The base image. Keep everything unchanged except the head: body pose, body proportions, neck, shoulders, clothing, lighting, background, camera angle and composition.

[Image 2 - head reference]
Transfer the complete head: face, facial features, skin tone, ears, head shape, hairline, hairstyle, hair color and hair length. The hair comes from Image 2, not Image 1.

[Rules]
- Only the head may change. Do not change Image 1's body, clothing, pose or background.
- Replace Image 1's hairstyle completely with Image 2's hairstyle; do not blend the two hairstyles.
- Blend the new head at the neck with matching skin tone, skin texture and lighting.
- Photorealistic, seamless, natural proportions.

[Output]
One photorealistic image: Image 1's body with Image 2's entire head and hairstyle."""
FACESWAP_PRESET_FILE = APP_DIR / "data" / "prompts" / "faceswap_preset.txt"
_FACESWAP_CACHE: dict = {"mtime": 0.0, "text": FACESWAP_PROMPT}


def _faceswap_prompt() -> str:
    try:
        mtime = FACESWAP_PRESET_FILE.stat().st_mtime
    except OSError:
        return FACESWAP_PROMPT
    if _FACESWAP_CACHE["mtime"] == mtime:
        return _FACESWAP_CACHE["text"]
    try:
        text = FACESWAP_PRESET_FILE.read_text(encoding="utf-8").strip()
    except Exception:  # noqa: BLE001
        return FACESWAP_PROMPT
    if not text:
        text = FACESWAP_PROMPT
    _FACESWAP_CACHE.update(mtime=mtime, text=text)
    return text


def pose_transfer_prompt(user: str, identity_desc: str = "", pose_desc: str = "") -> str:
    """双图组合：沿用路线③验证过的 <image 1>/<image 2> 姿势迁移配方，再附加场景描述。"""
    parts = ["[Task]\nReplace the body pose of <image 2> with the body pose of <image 1>. "
             "Keep the character, face, hairstyle, skin tone and identity of <image 2>."]
    if pose_desc:
        parts.append(f'[Pose]\nThe target pose is "{pose_desc}". Reproduce it exactly: body orientation, '
                     "limb positions, leg placement, head direction and the camera view angle.")
    if identity_desc:
        parts.append(f'[Character]\nThe character in <image 2>: "{identity_desc}".')
    parts.append(f"[Scene]\n{user or 'Keep the scene natural and consistent with the character.'}\n"
                 "Scene details must not change the body pose.")
    parts.append("[Rules]\nThe output must use the pose from <image 1>, not the original pose of <image 2>. "
                 "Do not copy the identity, clothing or background of <image 1>.")
    return "\n\n".join(parts)


def compose_prompt(has_identity: bool, has_pose: bool, user: str,
                   identity_desc: str = "", pose_desc: str = "") -> str:
    parts = ["[Task]\nGenerate a new character image based on the provided references and user instructions."]
    if has_identity:
        text = ("[Identity Reference]\nUse the identity image only as a reference for facial identity "
                "and facial features. Do not copy its clothing, pose or background.")
        if identity_desc:
            text += f'\nReference identity: "{identity_desc}".'
        parts.append(text)
    if has_pose:
        text = ("[Pose Reference]\nUse the pose image as a reference for body posture, limb positions, "
                "head orientation and gesture. Do not copy the pose reference's facial identity, "
                "clothing or background.")
        if pose_desc:
            text += (f'\nReference pose: "{pose_desc}". Follow this pose precisely, including body '
                     "orientation, limb placement and the camera view angle.")
        parts.append(text)
    parts.append(f"[User Instructions]\n{user or 'Create a natural, well-composed character image.'}")
    parts.append("[Output Requirements]\nMaintain natural anatomy, realistic proportions, and visual consistency.")
    return "\n\n".join(parts)
MAX_ITEMS = 50
# 单次提交上限。一个 job 内部是串行跑的，中途不让位；实测单张 26–30 秒，
# 50 张会独占后端近半小时，别的人在这期间看不到任何“前面有人在跑”的提示。
MAX_ITEMS_PER_JOB = int(os.environ.get("MAX_ITEMS_PER_JOB", "10"))
# 每人同时排队任务数上限（次要限制，防止堆很多 1 张的任务）。
# 真正的公平约束是下面的“排队总张数”。
MAX_QUEUED_PER_USER = int(os.environ.get("MAX_QUEUED_PER_USER", "10"))
# 每人同时排队的【总张数】上限。
# 一个 job 内 items 串行、中途不让位，所以按张数卡才真正限制了独占时长：
# 10 张 ≈ 5 分钟。只卡任务个数是不够的（10 个任务×10 张 = 100 张 ≈ 47 分钟）。
MAX_QUEUED_ITEMS_PER_USER = int(os.environ.get("MAX_QUEUED_ITEMS_PER_USER", "10"))

# 传输配置：直连本机→远端只有 5–12KB/s，超过阈值的文件直接走 HF 桶
HF_CLI = "/root/venv/bin/hf"
HF_CLI_REMOTE = "/venv/main/bin/hf"
HF_BUCKET = os.environ.get("HF_BUCKET", "").rstrip("/")
HF_TOKEN_REMOTE = os.environ.get("HF_TOKEN_REMOTE", "~/.hf_token")
DIRECT_MAX = 64 * 1024          # ≤64KB 才尝试直连 scp
IMG_COMPRESS_MIN = 256 * 1024   # 大于 256KB 的输入图先转 JPEG
IMG_JPEG_QUALITY = 92
SHARD_COUNT = 4                 # 结果包分片并行上传（绕单连接限速）
SHARD_FETCH = int(os.environ.get("SHARD_FETCH", "1"))  # 结果回传并行分片数，1=关闭
# 实测（RackNerd→AutoDL，走 Cloudflare 隧道，2026-12-10）：
#   256KB 单流 225KB/s，分片(2/4/8) 均 104KB/s
#   1MB   单流 879KB/s，分片 400KB/s
#   4MB   单流 2618KB/s，分片 1400–1560KB/s
# 即单流不再被限速，分片反而多付 ~2.4s 握手/启动开销。默认关闭，仅当链路
# 重新出现「单流限制」时用 SHARD_FETCH=4 开回来。
SHARD_FETCH_MAX = 8
SHARD_FETCH_MIN = 128 * 1024    # 小于 128KB 不值得分片
TIMINGS_FILE = APP_DIR / "data" / "timings.log"

# SSH 后端（实例需保持开机；有 API Token 时支持远程关机）
AUTODL_PY = "/root/miniconda3/bin/python"
AUTODL_START = "/root/start_comfy.sh"
# 首次启动要先把 30GB 模型从持久盘 rsync 到数据盘，180 秒远远不够。
# 历史 14 个失败任务（25%）都是卡在这里，报的是「ComfyUI 未就绪」。
AUTODL_MODEL_FS_READY = "/root/autodl-fs/models/.READY"
AUTODL_MODEL_DST_READY = "/root/autodl-tmp/models/.READY"
COMFY_WAIT = int(os.environ.get("COMFY_WAIT", "180"))
COMFY_RESTORE_WAIT = int(os.environ.get("COMFY_RESTORE_WAIT", "900"))
AUTODL_COMFY = "/root/ComfyUI"
AUTODL_VNCCS_LIB = "/root/ComfyUI/custom_nodes/ComfyUI_VNCCS_Utils/PoseLibrary"
AUTODL_FILE = Path(os.environ.get("AUTODL_CONFIG_FILE") or (APP_DIR / "data" / "autodl.json"))
AUTODL_DEFAULT = {
    "host": os.environ.get("BACKEND_HOST") or os.environ.get("AUTODL_HOST", ""),
    "port": int(os.environ.get("BACKEND_PORT") or os.environ.get("AUTODL_PORT") or 0),
}
AUTODL_ROUTES = ("t2i", "edit", "pose", "vnccs")
AUTODL_API_BASE = "https://api.autodl.com"
AUTODL_TOKEN = Path(
    os.environ.get("BACKEND_TOKEN_FILE")
    or os.environ.get("AUTODL_TOKEN_FILE")
    or str(APP_DIR / "data" / "backend_token")
)
HF_TOKEN_FILE = Path(os.environ.get("HF_TOKEN_FILE", str(APP_DIR / "data" / "hf_token")))

app = Flask(__name__, static_folder=str(APP_DIR / "static"), static_url_path="/static")

# 反向代理（nginx / Cloudflare）后取真实客户端 IP 与协议，
# 否则 request.remote_addr 恒为 127.0.0.1，登录限流会退化成全局共享计数器。
from werkzeug.middleware.proxy_fix import ProxyFix  # noqa: E402

app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

USER_STORE = UserStore(APP_DIR / "data" / "app.db")
USER_STORE.init_db()
app.extensions["user_store"] = USER_STORE
app.register_blueprint(create_auth_blueprint(USER_STORE))
app.register_blueprint(create_admin_blueprint(USER_STORE))
NOWPAY_STORE = ImageQuotaStore(USER_STORE.connect)
NOWPAY_STORE.init_db()
try:
    NOWPAY = NowPayClient.from_env()
except (ImportError, OSError, KeyError, ValueError):
    app.logger.error("Vibe Pay is enabled but its server configuration could not be loaded")
    NOWPAY = None
NOWPAY_POINTS = None
NOWPAY_POINTS_STORE = None
_points_product_id = os.environ.get("NOWPAY_POINTS_PRODUCT_ID", "").strip()
if _points_product_id and NOWPAY is not None:
    if _points_product_id == NOWPAY.product_id:
        app.logger.error("Vibe Pay points and legacy products must have different IDs")
    else:
        NOWPAY_POINTS = NowPayClient.from_env(product_id=_points_product_id, quota_unit="POINT")
        NOWPAY_POINTS_STORE = PointsTopUpStore(USER_STORE)
        NOWPAY_POINTS_STORE.init_db()

_STORAGE_CACHE: dict[int, tuple[float, dict]] = {}
NOWPAY_MEMBER = None
_member_decisions = {}
_member_decision_lock = threading.Lock()
try:
    NOWPAY_MEMBER = NowPayClient.from_env(
        product_id=os.environ.get("NOWPAY_MEMBER_PRODUCT_ID", "DIRECT_5c7a7cd338fc3649a65327a8d8e67b0b"))
except (ImportError, OSError, KeyError, ValueError):
    app.logger.error("Vibe Pay membership configuration could not be loaded")


@app.post("/api/nowpay/member")
@csrf_required
def api_nowpay_member():
    if NOWPAY_MEMBER is None or g.user.get("status") != "active":
        return jsonify({"error": "会员购买暂不可用"}), 404
    if not g.user.get("email_verified_at"):
        return jsonify({"error": "购买前请先验证邮箱", "code": "email_unverified"}), 403
    try:
        catalog = NOWPAY_MEMBER.member_catalog()
        result = NOWPAY_MEMBER.member_consult(g.user["id"])
        USER_STORE.set_paid_member(g.user["id"], result["decision"] == "ALLOW")
        with _member_decision_lock:
            _member_decisions[g.user["id"]] = (time.monotonic(), result["decision"])
        result["is_member"] = bool(USER_STORE.get_user(g.user["id"])["is_member"])
        if catalog["status"] != "ENABLED":
            result.pop("purchase_url", None)
            result.pop("purchase_qr_code", None)
        return jsonify({**result, "price": catalog["price"]})
    except NowPayError as exc:
        return _nowpay_error(exc)

_STORAGE_CACHE_LOCK = threading.Lock()
_STORAGE_CACHE_TTL = 30.0


def _invalidate_storage_cache(user_id: int | None = None) -> None:
    with _STORAGE_CACHE_LOCK:
        if user_id is None:
            _STORAGE_CACHE.clear()
        else:
            _STORAGE_CACHE.pop(int(user_id), None)


def _safe_file_size(path: Path) -> int:
    try:
        return path.stat().st_size if path.is_file() else 0
    except OSError:
        return 0


def _user_storage_breakdown(user_id: int, force: bool = False) -> dict:
    uid = int(user_id)
    now = time.monotonic()
    if not force:
        with _STORAGE_CACHE_LOCK:
            cached = _STORAGE_CACHE.get(uid)
            if cached and (now - cached[0]) < _STORAGE_CACHE_TTL:
                return dict(cached[1])

    outputs_bytes = 0
    seen_out: set[str] = set()
    with JOBS_LOCK:
        user_jobs = [job for job in JOBS.values() if job.get("owner_id") == uid]
    for job in user_jobs:
        for it in job.get("items") or []:
            rel = str(it.get("file") or "")
            if rel and rel not in seen_out:
                seen_out.add(rel)
                outputs_bytes += _safe_file_size(OUT_DIR / rel)

    materials_bytes = 0
    try:
        for stem, meta in (_portrait_meta() or {}).items():
            if isinstance(meta, dict) and meta.get("owner_id") == uid:
                for ext in (".webp", ".png", ".jpg", ".jpeg"):
                    p = REF_PORTRAIT_DIR / f"{stem}{ext}"
                    if p.is_file():
                        materials_bytes += _safe_file_size(p)
                        break
    except Exception:  # noqa: BLE001
        pass
    try:
        for stem, meta in (_pose_meta() or {}).items():
            if isinstance(meta, dict) and meta.get("owner_id") == uid:
                for ext in (".png", ".webp", ".jpg", ".jpeg"):
                    p = REF_POSE_DIR / f"{stem}{ext}"
                    if p.is_file():
                        materials_bytes += _safe_file_size(p)
                        break
    except Exception:  # noqa: BLE001
        pass
    try:
        for stem, meta in (_read_costume_metadata() or {}).items():
            if isinstance(meta, dict) and meta.get("owner_id") == uid:
                materials_bytes += _safe_file_size(REF_COSTUME_DIR / f"{stem}.webp")
    except Exception:  # noqa: BLE001
        pass

    result = {
        "outputs_bytes": outputs_bytes,
        "materials_bytes": materials_bytes,
        "used_bytes": outputs_bytes + materials_bytes,
    }
    with _STORAGE_CACHE_LOCK:
        _STORAGE_CACHE[uid] = (now, result)
    return dict(result)


def _user_storage_bytes(user_id: int) -> int:
    return _user_storage_breakdown(user_id)["used_bytes"]


def _check_storage_quota(user: dict | None, extra_bytes: int = 0):
    if not user:
        return None
    quota_mb = int(user.get("storage_quota_mb") or 0)
    if quota_mb <= 0:
        return None
    quota_bytes = quota_mb * 1024 * 1024
    used = _user_storage_bytes(user["id"])
    if used + max(0, int(extra_bytes)) >= quota_bytes:
        used_mb = used / (1024 * 1024)
        return jsonify({
            "error": f"存储空间已达上限（{used_mb:.0f} MB / {quota_mb} MB），请先在历史记录或素材库中清理旧文件"
        }), 413
    return None


app.extensions["storage_usage_fn"] = _user_storage_bytes


@app.get("/api/storage/me")
def api_storage_me():
    user = g.user
    breakdown = _user_storage_breakdown(user["id"], force=request.args.get("fresh") == "1")
    quota_mb = int(user.get("storage_quota_mb") or 0)
    quota_bytes = quota_mb * 1024 * 1024 if quota_mb > 0 else 0
    percent = round(min(100.0, breakdown["used_bytes"] * 100.0 / quota_bytes), 1) if quota_bytes > 0 else 0.0
    return jsonify({
        **breakdown,
        "quota_mb": quota_mb,
        "quota_bytes": quota_bytes,
        "percent": percent,
    })


def _bootstrap_admin() -> None:
    email = os.environ.get("ADMIN_EMAIL", "").strip().lower()
    password = os.environ.get("ADMIN_PASSWORD", "")
    if email and password and not USER_STORE.get_user_by_email(email):
        USER_STORE.create_user(email, password, "管理员", role="admin", status="active", adult_allowed=1)


_bootstrap_admin()


@app.before_request
def _require_login():
    path = request.path
    if not (path.startswith("/api/") or path.startswith("/out/")):
        return None
    if path.startswith("/api/auth/"):
        return None
    user = USER_STORE.user_from_session(request.cookies.get(SESSION_COOKIE, ""))
    if not user:
        return jsonify({"error": "未登录"}), 401
    g.user = user
    if user.get("paid_member") and NOWPAY_MEMBER is not None and path != "/api/nowpay/member":
        try:
            with _member_decision_lock:
                cached = _member_decisions.get(user["id"])
                if cached is None or time.monotonic() - cached[0] >= 60:
                    decision = NOWPAY_MEMBER.member_consult(user["id"])["decision"]
                    _member_decisions[user["id"]] = (time.monotonic(), decision)
                else:
                    decision = cached[1]
            USER_STORE.set_paid_member(user["id"], decision == "ALLOW")
            g.user = USER_STORE.get_user(user["id"])
        except NowPayError as exc:
            return _nowpay_error(exc)
    return None


def _nowpay_error(exc):
    if exc.status >= 500:
        app.logger.warning("Vibe Pay request could not be completed (%s)", exc.code)
    return jsonify({"error": str(exc), "code": exc.code}), exc.status


@app.get("/api/account/credits")
def api_account_credits():
    kind = request.args.get("kind", "all")
    before = request.args.get("before", type=int)
    if kind not in ("all", "recharge") or ("before" in request.args and (before is None or not 0 < before < 2**63)):
        return jsonify({"error": "无效的记录筛选"}), 400
    where = ["user_id=?"]
    params = [g.user["id"]]
    if kind == "recharge":
        where.append("reason='nowpay_points'")
    if before is not None:
        where.append("id<?")
        params.append(before)
    with contextlib.closing(USER_STORE.connect()) as con:
        rows = con.execute(
            "SELECT id, delta, balance_after, reason, created_at FROM credit_ledger WHERE "
            + " AND ".join(where) + " ORDER BY id DESC LIMIT 31", params).fetchall()
    return jsonify({"entries": [dict(row) for row in rows[:30]],
                    "next_before": rows[29]["id"] if len(rows) > 30 else None}), 200, {"Cache-Control": "no-store", "Vary": "Cookie"}


@app.get("/api/nowpay/config")
def api_nowpay_config():
    return jsonify({"enabled": (NOWPAY_POINTS is not None or NOWPAY is not None)
                               and g.user.get("status") == "active",
                    "unit": "POINT" if NOWPAY_POINTS is not None else "COUNT",
                    "legacy_enabled": NOWPAY is not None})


@app.get("/api/nowpay")
def api_nowpay_info():
    checkout = NOWPAY_POINTS or NOWPAY
    if checkout is None or g.user.get("status") != "active":
        return jsonify({"error": "生图次数包暂不可用"}), 404
    user_id = g.user["id"]
    balance_only = request.args.get("balance_only") == "1"
    legacy = NOWPAY
    if legacy is not None:
        try:
            NOWPAY_STORE.refresh_pending(user_id, legacy)
        except NowPayError as exc:
            if exc.code not in ("consume_pending", "consume_failed", "CONSUME_REQUEST_NOT_FOUND"):
                app.logger.warning("Vibe Pay consumption status unavailable (%s)", exc.code)
    data = {"remaining": None, "available_locally": NOWPAY_STORE.available(user_id),
            "unit": "POINT" if NOWPAY_POINTS is not None else "COUNT",
            "credits": g.user["credits"],
            "requires_email_verification": not bool(g.user.get("email_verified_at")),
            "status": None, "options": []}
    if not balance_only or NOWPAY_POINTS is None:
        try:
            data["remaining"] = checkout.balance(user_id)
        except NowPayError as exc:
            app.logger.warning("Vibe Pay balance unavailable (%s)", exc.code)
    if not balance_only:
        try:
            data.update(_nowpay_catalog(checkout))
        except NowPayError as exc:
            app.logger.warning("Vibe Pay catalog unavailable (%s)", exc.code)
    if NOWPAY_POINTS is not None:
        data["legacy_remaining"] = 0
        if legacy is not None:
            try:
                data["legacy_remaining"] = legacy.balance(user_id)
            except NowPayError:
                data["legacy_remaining"] = None
    return jsonify(data)


_NOWPAY_CATALOG_LOCK = threading.Lock()
_NOWPAY_CATALOG_TTL = 60
_NOWPAY_CATALOG_FALLBACK = 240
_NOWPAY_CATALOG_TRANSIENT = {"gateway_unknown", "SYSTEM_ERROR", "isp.unknow-error", "20000"}
_nowpay_catalog_snapshot = None


def _nowpay_catalog(checkout, *, allow_fallback=False):
    global _nowpay_catalog_snapshot
    with _NOWPAY_CATALOG_LOCK:
        snapshot = _nowpay_catalog_snapshot
        if snapshot is not None and snapshot[0] is not checkout:
            snapshot = None
        if snapshot is not None and snapshot[1] > time.monotonic():
            return snapshot[2]
        try:
            data = checkout.catalog()
        except NowPayError as exc:
            if exc.code not in _NOWPAY_CATALOG_TRANSIENT:
                raise
            if allow_fallback and snapshot is not None and snapshot[1] + _NOWPAY_CATALOG_FALLBACK > time.monotonic():
                app.logger.warning("Vibe Pay catalog refresh failed (%s), displaying last confirmed tiers", exc.code)
                return {**snapshot[2], "catalog_stale": True}
            data = checkout.catalog()
        _nowpay_catalog_snapshot = (checkout, time.monotonic() + _NOWPAY_CATALOG_TTL, data)
        return data


@app.get("/api/nowpay/catalog")
def api_nowpay_catalog():
    checkout = NOWPAY_POINTS or NOWPAY
    if checkout is None or g.user.get("status") != "active":
        return jsonify({"error": "充值暂不可用"}), 404
    try:
        return jsonify({**_nowpay_catalog(checkout, allow_fallback=True), "unit": "POINT" if NOWPAY_POINTS else "COUNT",
                        "requires_email_verification": not bool(g.user.get("email_verified_at"))})
    except NowPayError as exc:
        if exc.code in _NOWPAY_CATALOG_TRANSIENT:
            return _nowpay_error(NowPayError(exc.code, "暂时无法加载充值档位，请点击刷新余额和档位。"))
        return _nowpay_error(exc)


@app.post("/api/nowpay/purchase")
@csrf_required
def api_nowpay_purchase():
    checkout = NOWPAY_POINTS or NOWPAY
    if checkout is None or g.user.get("status") != "active":
        return jsonify({"error": "生图次数包暂不可用"}), 404
    if not g.user.get("email_verified_at"):
        return jsonify({"error": "购买前请先验证邮箱", "code": "email_unverified"}), 403
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "无效的购买请求"}), 400
    sku_id, request_id = data.get("sku_id"), data.get("request_id")
    if (not isinstance(sku_id, str) or not 0 < len(sku_id) <= 32
            or not isinstance(request_id, str) or not NOWPAY_REQUEST_ID.fullmatch(request_id)):
        return jsonify({"error": "无效的购买档位或请求编号"}), 400
    try:
        if not any(option["sku_id"] == sku_id for option in _nowpay_catalog(checkout)["options"]):
            raise NowPayError("sku_unavailable", "该档位当前不可购买，请刷新", 409)
        user_id = g.user["id"]
        NOWPAY_STORE.remember_purchase(user_id, request_id, sku_id)
        return jsonify(checkout.purchase(user_id, sku_id, request_id))
    except NowPayError as exc:
        return _nowpay_error(exc)


@app.post("/api/nowpay/claim-points")
@csrf_required
def api_nowpay_claim_points():
    if NOWPAY_POINTS is None or g.user.get("status") != "active":
        return jsonify({"error": "积分充值暂不可用"}), 404
    if not g.user.get("email_verified_at"):
        return jsonify({"error": "领取充值积分前请先验证邮箱", "code": "email_unverified"}), 403
    user_id = g.user["id"]
    try:
        added = NOWPAY_POINTS_STORE.claim(NOWPAY_POINTS, user_id)
    except NowPayError as exc:
        return _nowpay_error(exc)
    return jsonify({"added": added, "credits": USER_STORE.get_user(user_id)["credits"]})

def _adult_access() -> bool:
    """能否看无审查内容。**会员 + 已确认 18+**，管理员恒放行。

    条件写在 user_system.adult_access_for() 里，这里只做代理——
    前端也从同一个函数拿结果（_public_user 的 adult_access 字段），
    两边共用一条规则，不会出现“接口放行但界面隐藏”的偏差。

    这是真正的服务端门禁 —— 前端隐藏按钮不算控制，这个函数才算。
    """
    return adult_access_for(g.user)


@app.post("/api/adult/ack")
def api_adult_ack():
    """用户点「无审查模式」后的 18+ 确认。

    唯一门槛是会员：开通会员就等于获得自助开启的资格，不需要管理员逐人点头。
    确认之后 adult_ack_version 才跟上，_adult_access() 才会放行 ——
    这就是“点了按钮还要过弹窗”那一步。非会员在这里就被拦住，不靠前端。
    """
    ip = client_ip()
    if g.user.get("role") != "admin" and not g.user.get("is_member"):
        return jsonify({"error": "无审查内容属于会员权益，开通会员后可自行开启"}), 403
    info = USER_STORE.record_adult_ack(g.user["id"], ip)
    USER_STORE.audit(g.user, "adult.ack", str(g.user.get("uid") or ""),
                     "version=%s" % info.get("current_version"), ip)
    # g.user 是本次请求开始时的快照，刚写的 ack_version 不在里面，
    # 必须重读一次，否则会回一个“确认成功但仍然无权”的自相矛盾结果。
    fresh = USER_STORE.get_user(g.user["id"]) or g.user
    return jsonify({"ok": True, "adult_access": adult_access_for(fresh),
                    "adult_ack": info})


@app.post("/api/adult/unlock")
def api_adult_unlock():
    """保留端点只为兼容旧前端缓存。

    现在没有“会话级解锁”这回事：能否看只由会员身份 + 本人 18+ 确认决定，
    所以这里不写任何状态，只把当前真实结果告诉前端。
    """
    if not _adult_access():
        return jsonify({"error": "无审查内容属于会员权益，开通会员后可在个人设置中自行开启"}), 403
    return jsonify({"ok": True, "adult_unlocked": True})


@app.post("/api/adult/lock")
def api_adult_lock():
    """同上：只是回报当前状态，不改任何标记。"""
    return jsonify({"ok": True, "adult_unlocked": _adult_access()})


JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.RLock()
SCRIPTED_CANCEL_ROUTES = {"i2v", "t2i", "edit", "faceswap", "compose_both", "compose_identity",
                          "compose_pose", "compose_none", "compose_reference", "pose"}
GENERATION_WORKERS: dict[str, tuple[str, int, str]] = {}
GENERATION_DISPATCHERS: set[tuple[str, str]] = set()


def _generation_key(job: dict) -> tuple[str, str]:
    return job.get("platform", "vast"), job.get("instance") or ""


def _queued_generations(key: tuple[str, str]) -> list[dict]:
    return sorted(
        (job for job in JOBS.values() if job["status"] == "queued" and _generation_key(job) == key),
        key=lambda job: job["queue_order"],
    )


def _generation_execution_order(key: tuple[str, str]) -> list[dict]:
    queued = _queued_generations(key)
    if key[0] != "autodl":
        return queued
    # MiniMax needs the image queue drained before it can release the image models.
    last_image = max((i for i, job in enumerate(queued) if job.get("route") != "i2v"), default=-1)
    if last_image < 0:
        return queued
    before, deferred = [], []
    for job in queued[:last_image + 1]:
        (deferred if job.get("route") == "i2v" else before).append(job)
    return before + deferred + queued[last_image + 1:]


def _enqueue_generation(job: dict) -> None:
    key = _generation_key(job)
    with JOBS_LOCK:
        queued = _queued_generations(key)
        job["queue_order"] = queued[-1]["queue_order"] + 1 if queued else 1
        job["queue_revision"] = 0
        JOBS[job["id"]] = job
        start_dispatcher = key not in GENERATION_DISPATCHERS
        if start_dispatcher:
            GENERATION_DISPATCHERS.add(key)
        _save_jobs()
    if start_dispatcher:
        threading.Thread(target=_dispatch_generations, args=(key,), daemon=True).start()


def _image_credit_rate(params: dict) -> int:
    """定价以实际底模、LoRA 和步数为准。"""
    if params.get("model") == QWEN_MODELS["chatr"][1] and params.get("lora") == TURBO_IMAGE_LORA:
        steps = params["steps"]
        if steps <= 3:
            return 1
        if steps == 4:
            return 2
    return 3


def _enqueue_with_credits(job: dict, video_seconds: float = 0):
    route = job["route"]
    if route != "i2v":
        job["credits_per_image"] = _image_credit_rate(job["params"])
    cost = job_credit_cost(route, job["total"], video_seconds,
                           image_unit_cost=job.get("credits_per_image", 1))
    owner_id, job_id = job["owner_id"], job["id"]
    if not USER_STORE.reserve_credits(owner_id, cost, job_id):
        return jsonify({"error": "积分不足"}), 402
    job["credits_charged"] = cost
    job["credits_refunded"] = False
    try:
        _enqueue_generation(job)
    except Exception:  # noqa: BLE001
        USER_STORE.refund_credits(owner_id, cost, job_id)
        job["credits_refunded"] = True
        return jsonify({"error": "任务入队失败，积分已返还"}), 500
    return None


def _dispatch_generations(key: tuple[str, str]) -> None:
    while True:
        with JOBS_LOCK:
            queued = _generation_execution_order(key)
            if not queued:
                GENERATION_DISPATCHERS.remove(key)
                return
            job = queued[0]
            job["status"] = "running"
            _save_jobs()
        try:
            _run_job(job["id"])
        except Exception as exc:
            with JOBS_LOCK:
                canceled = job.get("cancel")
                job["status"] = "canceled" if canceled else "failed"
                job["error"] = "已取消" if canceled else str(exc)[:300]
                for item in job["items"]:
                    if item["status"] in ("pending", "running"):
                        item["status"] = job["status"]
                        item["error"] = job["error"]
                job["failed"] = sum(item["status"] == "failed" for item in job["items"])
                _save_jobs()


def _generation_position(job: dict) -> dict:
    return {"id": job["id"], "queue_order": job.get("queue_order"), "queue_revision": job.get("queue_revision", 0)}


def _job_eta_seconds(job: dict) -> float | None:
    """估算一个 job 还要跑多久（含它自己的每一项）。

    用 timings.log 里同 (路线,步数) 的历中位数；样本不足就用全体已成功
    任务的中位数。估不出来就返回 None，宁可不说也不要乱说。
    """
    total_items = len(job.get("items") or [])
    done = sum(1 for it in (job.get("items") or []) if it.get("status") == "done")
    remain = max(0, total_items - done)
    if remain == 0:
        return 0.0
    buckets = _eta_buckets()
    key = _eta_key(job.get("route"), (job.get("params") or {}).get("steps"))
    vals = _recent_samples(buckets.get(key, []))
    if len(vals) < ETA_MIN_SAMPLES:
        pooled: list[float] = []
        for v in buckets.values():
            pooled.extend(_recent_samples(v))
        vals = _recent_samples(pooled)
    if not vals:
        return None
    vals = sorted(vals)
    median = vals[len(vals) // 2]
    return float(median) * remain


def _queue_ahead_for(job: dict) -> dict | None:
    """这个 job 前面还有多少人在等 / 多少张图 / 大约多久。

    只返回计数，不泄露别人的任务内容：
    前端需要知道“为什么我在等”，但不需要知道别人在生成什么。
    只统计同一后端（platform+instance）的队列，因为不同实例互不阻塞。
    """
    if job.get("status") != "queued":
        return None
    key = _generation_key(job)
    ahead_jobs = 0
    ahead_items = 0
    eta_seconds = 0.0
    eta_known = True
    for other in _generation_execution_order(key):
        if other["id"] == job["id"]:
            break
        ahead_jobs += 1
        ahead_items += len(other.get("items") or [])
        est = _job_eta_seconds(other)
        if est is None:
            eta_known = False
        else:
            eta_seconds += est
    # 正在跑的那个不占 queue_order，也要算进去
    for other in JOBS.values():
        if other["id"] == job["id"] or other.get("status") != "running":
            continue
        if _generation_key(other) != key:
            continue
        est = _job_eta_seconds(other)
        if est is None:
            eta_known = False
        else:
            eta_seconds += est
    return {
        "ahead_jobs": ahead_jobs,
        "ahead_items": ahead_items,
        "eta_seconds": round(eta_seconds) if eta_known else None,
        "estimated": eta_known,
    }
JOBS_FILE = APP_DIR / "data" / "jobs.json"
JOBS_FILE.parent.mkdir(parents=True, exist_ok=True)

# 合并写入的节流参数，见 _save_jobs()
JOBS_FLUSH_INTERVAL = 2.0
_JOBS_WRITE_LOCK = threading.Lock()
_JOBS_PENDING_LOCK = threading.Lock()
_JOBS_PENDING: dict = {"dirty": False, "timer": None}

# jobs.json 拆分：把"还会变"和"已经冻住"的任务分开写。
#
# 实测（2026-12-10，1094 个任务）：全量序列化 84ms + 写盘 22ms，且 json.dumps
# 是在持有 JOBS_LOCK 期间做的 —— 会阻塞前端每几秒一次的 /api/jobs 轮询。
# 而近 24 小时只有 43 个任务（0.11MB），其余 1051 个早已 done 不会再变。
#
# 所以：活跃任务写 jobs.json（热文件，小），冻结任务写 jobs-archive.json
# （冷文件，只在有任务被冻结/解冻时才重写）。
JOBS_ARCHIVE_FILE = JOBS_FILE.with_name("jobs-archive.json")

# 任务结束多久后算"冻结"。取 6 小时：覆盖前端翻历史、光箱查看、
# 以及生成后可能的状态修正，之后再改的可能性极低。
JOBS_ACTIVE_WINDOW = 6 * 3600
_JOBS_ARCHIVE_STATE: dict = {"ids": None}   # 上次写入归档时的 id 集合摘要


def _job_is_hot(job: dict, now: float) -> bool:
    """还会变的任务：排队/运行中，或刚结束不久。

    判定时间只取一个：finished_at 优先（终态任务该看结束时间），
    没有再用 created。早先写法是“任一个时间戳够新就算活跃”，
    结果一个跑了两天但刚刚建的任务会一直被当成活跃，永远归不了档。
    """
    if str(job.get("status") or "") in ("queued", "running"):
        return True
    for key in ("finished_at", "created"):
        raw = job.get(key)
        if not raw:
            continue
        try:
            ts = datetime.fromisoformat(str(raw)).timestamp()
        except ValueError:
            continue
        return (now - ts) < JOBS_ACTIVE_WINDOW
    # 没有任何可用时间戳：保守当作活跃，宁多写不乱归档
    return True


def _split_jobs(now: float) -> tuple[dict, dict]:
    hot, cold = {}, {}
    for job_id, job in JOBS.items():
        (hot if _job_is_hot(job, now) else cold)[job_id] = job
    return hot, cold


def _write_json_atomic(path, payload: str) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(path)


def _flush_jobs() -> None:
    """落盘：活跃任务全量写，冻结任务只在集合变化时才重写。

    关键改进：json.dumps 只对活跃集合做（实测 ~0.11MB 而非 2.9MB），
    持锁时间从 84ms 降到约 5ms，不再阻塞 /api/jobs 轮询。

    IMGGEN_NO_JOB_PERSIST=1 时直接跳过：诊断/审计脚本一 import app.py，
    退出就会走 atexit 把“它自己内存里的 JOBS”写回磁盘。如果那个脚本改过
    JOBS（比如清空后塞一个假任务测试），真实数据就被覆盖了。
    实际踩过一次：1094 条任务被写成 1 条。所有离线脚本必须带这个环境变量。
    """
    if os.environ.get("IMGGEN_NO_JOB_PERSIST") == "1":
        return
    with _JOBS_WRITE_LOCK:
        now = time.time()
        with JOBS_LOCK:
            for _job in JOBS.values():
                if (_job.get("status") == "failed" and not _job.get("cancel")
                        and _job.get("credits_charged") and not _job.get("credits_refunded")):
                    amount = int(_job.get("credits_charged") or 0)
                    owner = _job.get("owner_id")
                    image_rate = _job.get("credits_per_image")
                    if image_rate:
                        delivered = sum(item.get("status") == "done" and bool(item.get("file"))
                                        for item in _job.get("items", ()))
                        amount -= delivered * image_rate
                    if amount > 0 and owner:
                        USER_STORE.refund_credits(owner, amount, _job.get("id"))
                    _job["credits_refunded"] = True
            hot, cold = _split_jobs(now)
            hot_payload = json.dumps(hot, ensure_ascii=False)
            cold_ids = frozenset(cold)
            need_cold = _JOBS_ARCHIVE_STATE["ids"] != cold_ids
            settled_jobs = [
                (sum(item.get("status") == "done" and bool(item.get("file"))
                     for item in job["items"]), job["id"])
                for job in JOBS.values()
                if job.get("nowpay_image") and not job.get("nowpay_settled")
                and job.get("status") in ("done", "failed", "canceled")
            ]
            cold_payload = json.dumps(cold, ensure_ascii=False) if need_cold else None
        try:
            _write_json_atomic(JOBS_FILE, hot_payload)
            if cold_payload is not None:
                _write_json_atomic(JOBS_ARCHIVE_FILE, cold_payload)
                _JOBS_ARCHIVE_STATE["ids"] = cold_ids
        except Exception:  # noqa: BLE001
            return
        if settled_jobs:
            try:
                NOWPAY_STORE.settle_jobs(settled_jobs)
            except sqlite3.Error:
                app.logger.exception("Unable to finalize Vibe Pay image quotas")
                _save_jobs()
            else:
                with JOBS_LOCK:
                    for _, job_id in settled_jobs:
                        if job_id in JOBS:
                            JOBS[job_id]["nowpay_settled"] = True

def _save_jobs(force: bool = False) -> None:
    """标记需要落盘，合并写入。

    为什么不直接写：jobs.json 已有 3.1MB，而任务状态变得极频繁
    （queued -> running -> 每张图 done 都算一次），全量序列化 + 写盘
    会随任务数线性变慢 —— 1094 个任务时每次都要序列化 3MB。

    现在改为「标记 + 2 秒内合并一次」，20 个调用点不用改，写入次数降两个量级。
    代价：进程被 kill -9 时最多丢 2 秒的任务状态。可以接受 ——
    _load_jobs() 启动时会用磁盘上的结果图反向修正状态，
    真正要紧的成品图不在 jobs.json 里。
    """
    if force:
        _flush_jobs()
        return
    with _JOBS_PENDING_LOCK:
        _JOBS_PENDING["dirty"] = True
        if _JOBS_PENDING["timer"] is not None:
            return                       # 已排程，等它把这次变更一起带上
        timer = threading.Timer(JOBS_FLUSH_INTERVAL, _delayed_flush)
        timer.daemon = True
        _JOBS_PENDING["timer"] = timer
        timer.start()


def _delayed_flush() -> None:
    with _JOBS_PENDING_LOCK:
        _JOBS_PENDING["timer"] = None
        dirty = _JOBS_PENDING["dirty"]
        _JOBS_PENDING["dirty"] = False
    if dirty:
        _flush_jobs()


def _default_owner_id() -> int | None:
    admins = [u for u in USER_STORE.list_users() if u.get("role") == "admin"]
    return admins[0]["id"] if admins else None


def _load_jobs() -> None:
    """读入任务。先读归档（冷），再读热文件覆盖 —— 热文件优先。

    迁移兼容：老版本的单一 jobs.json 会被完整读入，下次 flush 时
    自动按 6 小时窗口拆成两个文件。
    """
    for path in (JOBS_ARCHIVE_FILE, JOBS_FILE):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if isinstance(data, dict):
            # 不丢脏记录，只补默认值。
            # 丢掉等于永远看不见那条历史，而补默认值只是显示得不完整。
            # （实测过：直接排序/取值遇上缺字段会 500，所有人历史页都打不开）
            repaired = 0
            for jid, job in data.items():
                if not isinstance(job, dict):
                    continue
                if job.get("id") != jid:
                    job["id"] = jid
                if not isinstance(job.get("status"), str) or not job.get("status"):
                    job["status"] = "done"
                    repaired += 1
                if not isinstance(job.get("items"), list):
                    job["items"] = []
                    repaired += 1
                for key in ("total", "done", "failed"):
                    if not isinstance(job.get(key), int):
                        job[key] = len(job["items"]) if key == "total" else sum(
                            1 for it in job["items"] if isinstance(it, dict)
                            and it.get("status") == ("done" if key == "done" else "failed"))
                        repaired += 1
                if not isinstance(job.get("created"), str) or not job.get("created"):
                    job["created"] = ""
                    repaired += 1
                JOBS[jid] = job
            if repaired:
                app.logger.warning("repaired %d missing field(s) while loading %s",
                                   repaired, path.name)
    if _JOBS_ARCHIVE_STATE["ids"] is None:
        # 记下当前归档集合，避免启动后第一次 flush 就白写一遍冷文件
        try:
            cold = json.loads(JOBS_ARCHIVE_FILE.read_text(encoding="utf-8"))
            _JOBS_ARCHIVE_STATE["ids"] = frozenset(cold) if isinstance(cold, dict) else frozenset()
        except Exception:  # noqa: BLE001
            _JOBS_ARCHIVE_STATE["ids"] = None
    for job in NOWPAY_STORE.pending_jobs():
        JOBS.setdefault(job["id"], job)
    owner = _default_owner_id()
    if owner:
        for job in JOBS.values():
            job.setdefault("owner_id", owner)
    # 用磁盘上的结果图修正任务状态（重启后残留的 running/queued，或取图失败但图实际已生成）
    for job in JOBS.values():
        folder = OUT_DIR / job["id"]
        pngs = {}
        if folder.is_dir():
            for pattern in ("*.png", "*.webp"):
                for p in folder.glob(pattern):
                    if p.stem.isdigit():
                        pngs[int(p.stem)] = p
        if not pngs:
            if job.get("status") in ("queued", "running"):
                # 不要立刻判失败。生成已经改成远端独立会话执行，进程可能还活着、
                # 或者图已经算完只是没取回；盲目判失败会白扔 GPU 成果。
                # 交给 _recover_interrupted() 在后台确认，最终必然收敛到 done/failed。
                job["needs_recovery"] = True
                job.setdefault("recovery_attempts", 0)
            continue
        for i, item in enumerate(job.get("items", [])):
            p = pngs.get(i)
            if p is not None and item.get("status") != "done":
                item["status"] = "done"
                item["file"] = f"{job['id']}/{p.name}"
        total = len(job.get("items", []))
        done = sum(1 for i in job.get("items", []) if i.get("status") == "done")
        job["done"] = done
        job["failed"] = total - done
        if done == total and total:
            job["status"] = "done"
            job["error"] = None
    # 把磁盘上有结果图、但内存里没有的任务补进列表
    if OUT_DIR.is_dir():
        for d in sorted(OUT_DIR.iterdir()):
            if not d.is_dir() or d.name in JOBS:
                continue
            pngs = sorted(d.glob("*.png"))
            if not pngs:
                continue
            JOBS[d.name] = {
                "id": d.name, "instance": "", "route": "?", "seed_mode": "random",
                "seed": None, "stop_after": False, "status": "done", "error": None,
                "total": len(pngs), "done": len(pngs), "failed": 0,
                "created": datetime.fromtimestamp(d.stat().st_mtime).isoformat(timespec="seconds"),
                "items": [
                    {"idx": int(p.stem) if p.stem.isdigit() else i, "status": "done",
                     "file": f"{d.name}/{p.name}", "error": None}
                    for i, p in enumerate(pngs)
                ],
            }


_load_jobs()


# ---------- 重启后恢复 ----------

RECOVERY_MAX_ATTEMPTS = 1   # 自动重跑一次；再失败就判失败并退积分，不无限循环


def _job_backend(job: dict) -> tuple[str, int]:
    if job.get("platform") == "autodl":
        cfg = autodl_config()
        return cfg["host"], cfg["port"]
    return ssh_target(job["instance"])


def _recover_one(job: dict) -> None:
    """确认一个「重启时正在跑」的任务到底是完成了、还在跑，还是真丢了。

    顺序：远端有产物 → 直接取回；远端进程还活着 → 等它写完再取；都没有 → 重跑或判失败。
    """
    job_id = job["id"]
    root = f"/root/jobs/{job_id}"
    host, port = _job_backend(job)
    py = AUTODL_PY if job.get("platform") == "autodl" else REMOTE_PY

    rc, out, _ = _ssh(host, port, f"ls -1 {shlex.quote(root)}/out 2>/dev/null", timeout=30)
    produced = [ln.strip() for ln in (out or "").splitlines() if ln.strip()]

    if not produced:
        # 没有产物：看生成进程是否还活着，活着就等（最多 TIMEOUT），然后重新确认一次。
        tag = f"imggen-gen-{job_id}"
        alive = _remote_gen_alive(host, port, tag)
        if alive:
            _run_detached_wait(host, port, root, tag, job)
            _, out, _ = _ssh(host, port, f"ls -1 {shlex.quote(root)}/out 2>/dev/null", timeout=30)
            produced = [ln.strip() for ln in (out or "").splitlines() if ln.strip()]

    if produced:
        _finish_from_remote(job, host, port, py)
        return

    attempts = int(job.get("recovery_attempts") or 0)
    with JOBS_LOCK:
        job["recovery_attempts"] = attempts + 1
        job.pop("needs_recovery", None)
        if attempts + 1 <= RECOVERY_MAX_ATTEMPTS and not job.get("cancel"):
            job["status"] = "queued"
            job["error"] = None
            job["queue_order"] = 1
            _save_jobs()
            _enqueue_generation(job)   # 重新排队，若 gunicorn 又挂会再次进入恢复流程
            return
        job["status"] = "failed"
        job["error"] = job.get("error") or "服务重启，任务中断"
        for item in job.get("items", []):
            if item.get("status") in ("pending", "running"):
                item["status"] = "failed"
                item["error"] = job["error"]
        job["failed"] = sum(1 for it in job.get("items", []) if it.get("status") == "failed")
        _save_jobs()


def _run_detached_wait(host: str, port: int, root: str, tag: str, job: dict) -> None:
    """远端那轮生成还在跑：只等它的 .done，不重启、不重复生成。"""
    done = f"{root}/{GEN_DONE_MARK}"
    deadline = time.time() + TIMEOUT
    while time.time() < deadline:
        time.sleep(GEN_POLL)
        try:
            _, out, _ = _ssh(host, port, f"cat {shlex.quote(done)} 2>/dev/null || echo RUNNING",
                             timeout=25)
        except (OSError, subprocess.TimeoutExpired):
            _ssh_reset_master(host, port)
            continue
        if "RUNNING" not in (out or ""):
            return


def _finish_from_remote(job: dict, host: str, port: int, py: str) -> None:
    """远端已经有结果图，逐项取回并落状态。"""
    job_id = job["id"]
    batch = _item_batch(job)
    with JOBS_LOCK:
        job.pop("needs_recovery", None)
    try:
        if batch > 1:
            files = _fetch_outputs(job, 0, host, port, py, batch=batch)
            files = files if isinstance(files, list) else [files]
            for j, it in enumerate(job.get("items", [])):
                if j < len(files):
                    it["status"] = "done"
                    it["file"] = f"{job_id}/{Path(files[j]).name}"
                    it.pop("error", None)
        else:
            for idx, it in enumerate(job.get("items", [])):
                if it.get("status") == "done":
                    continue
                got = _fetch_outputs(job, idx, host, port, py)
                it["status"] = "done"
                it["file"] = f"{job_id}/{Path(got).name}"
                it.pop("error", None)
        with JOBS_LOCK:
            total = len(job.get("items", []))
            done = sum(1 for it in job.get("items", []) if it.get("status") == "done")
            job["done"] = done
            job["failed"] = total - done
            job["status"] = "done" if done == total and total else "failed"
            if job["status"] == "done":
                job["error"] = None
            _save_jobs()
        _log_timing(job)
    except Exception as exc:  # noqa: BLE001
        with JOBS_LOCK:
            job["status"] = "failed"
            job["error"] = f"重启后取回结果失败：{str(exc)[:240]}"
            job.pop("needs_recovery", None)
            _save_jobs()


def _recover_interrupted() -> None:
    """后台线程：把重启前没跑完的任务收敛掉，别让用户看到永远卡住的任务。"""
    time.sleep(5)   # 让 gunicorn 先起完、别和启动抢 SSH
    targets = [j for j in list(JOBS.values()) if j.get("needs_recovery")]
    if not targets:
        return
    for job in targets:
        if job.get("status") not in ("queued", "running"):
            continue
        try:
            _recover_one(job)
        except Exception as exc:  # noqa: BLE001
            with JOBS_LOCK:
                job["status"] = "failed"
                job["error"] = f"重启恢复失败：{str(exc)[:240]}"
                job.pop("needs_recovery", None)
                _save_jobs()


def _start_recovery() -> None:
    if not any(j.get("needs_recovery") for j in JOBS.values()):
        return
    threading.Thread(target=_recover_interrupted, daemon=True).start()


# ---------- 远端 ----------

def _run(cmd: list[str], timeout: int = 120) -> str:
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout).strip()[:400] or f"exit {p.returncode}")
    return p.stdout.strip()


def instance_info(instance_id: str) -> dict:
    import json

    raw = _run([VAST, "show", "instance", str(instance_id), "--raw"], timeout=60)
    d = json.loads(raw)
    return {
        "status": d.get("actual_status", "unknown"),
        "gpu": d.get("gpu_name", ""),
        "dph": float(d.get("dph_total") or 0.0),
    }


def ssh_target(instance_id: str, timeout: int = 60) -> tuple[str, int]:
    out = _run([VAST, "ssh-url", str(instance_id)], timeout=timeout)
    body = out.strip().removeprefix("ssh://")
    userhost, port = body.rsplit(":", 1)
    return userhost.split("@", 1)[-1], int(port)


def autodl_config() -> dict:
    """后端实例的 SSH 地址（host + port），可选 uuid 用于 API 关机。"""
    try:
        data = json.loads(AUTODL_FILE.read_text(encoding="utf-8"))
        host = str(data.get("host") or "").strip()
        port = int(data.get("port") or 0)
        if host and 0 < port < 65536:
            out = {"host": host, "port": port}
            inst_uuid = str(data.get("uuid") or "").strip()
            if inst_uuid:
                out["uuid"] = inst_uuid
            return out
    except Exception:  # noqa: BLE001
        pass
    return dict(AUTODL_DEFAULT)


def autodl_save(host: str, port: int, inst_uuid: str | None = None) -> None:
    cfg = autodl_config()
    if inst_uuid is None:
        inst_uuid = str(cfg.get("uuid") or "")
    data = {"host": host, "port": port}
    if inst_uuid:
        data["uuid"] = inst_uuid
    AUTODL_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = AUTODL_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(AUTODL_FILE)


def _autodl_api(path: str, body: dict) -> dict:
    if not AUTODL_TOKEN.is_file():
        raise RuntimeError(f"未配置后端 API Token（{AUTODL_TOKEN}），无法自动关机")
    token = AUTODL_TOKEN.read_text(encoding="utf-8").strip()
    req = urllib.request.Request(
        AUTODL_API_BASE + path,
        data=json.dumps(body).encode(),
        headers={"Authorization": token,
                 "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            result = json.loads(resp.read().decode())
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"后端 API 请求失败: {str(exc)[:150]}") from exc
    if result.get("code") != "Success":
        raise RuntimeError(result.get("msg") or "后端 API 返回失败")
    return result.get("data") or {}


def autodl_power_off() -> str:
    cfg = autodl_config()
    inst_uuid = str(cfg.get("uuid") or "").strip()
    if not inst_uuid:
        data = _autodl_api("/api/v1/dev/instance/pro/list",
                           {"page_index": 1, "page_size": 20})
        rows = data.get("list") or []
        if not rows:
            raise RuntimeError(
                "账号下没有「容器实例 Pro」：官方 API 只能管理 Pro 实例"
                "（uuid 以 pro- 开头），普通容器实例不支持 API 关机")
        if len(rows) > 1:
            raise RuntimeError(f"账号下有 {len(rows)} 台实例，无法确定关哪台；"
                               "请在后端配置中指定 uuid")
        inst_uuid = str(rows[0].get("uuid") or rows[0].get("instance_uuid") or "")
        if not inst_uuid:
            raise RuntimeError("实例列表里没有 uuid 字段，无法关机")
        autodl_save(cfg["host"], cfg["port"], inst_uuid=inst_uuid)
    _autodl_api("/api/v1/dev/instance/pro/power_off",
                {"instance_uuid": inst_uuid})
    return f"实例 {inst_uuid} 已关机"


_LORA_CACHE: dict[str, tuple[float, set[str] | None]] = {}
_LORA_CACHE_LOCK = threading.Lock()
_LORA_PROBES: set[str] = set()


def _probe_loras(key: str, instance_id: str, target: tuple[str, int] | None) -> None:
    names = None
    try:
        host, port = target if target is not None else ssh_target(instance_id, timeout=5)
        base = "/root/ComfyUI/models/loras" if target is not None else "/workspace/ComfyUI/models/loras"
        rc, out, _ = _ssh(
            host, port, f"ls -1 {base}/*.safetensors 2>/dev/null || true", timeout=8)
        if rc == 0:
            names = {Path(x).name for x in out.splitlines() if x.strip()}
    except Exception:  # noqa: BLE001
        pass
    with _LORA_CACHE_LOCK:
        previous = _LORA_CACHE.get(key)
        if previous is None and len(_LORA_CACHE) >= 64:
            _LORA_CACHE.pop(next(iter(_LORA_CACHE)))
        _LORA_CACHE[key] = (time.monotonic() + (120 if names is not None else 15),
                            names if names is not None else previous[1] if previous else None)
        _LORA_PROBES.discard(key)


def _available_loras(platform: str, instance_id: str = "") -> tuple[set[str] | None, bool]:
    """Return cached availability immediately and refresh the inventory in the background."""
    target = None
    if platform == "autodl":
        cfg = autodl_config()
        target = (cfg["host"], cfg["port"])
        if not target[0] or not target[1]:
            return None, False
        key = f"autodl:{target[0]}:{target[1]}"
    elif platform == "vast" and re.fullmatch(r"[0-9]{1,20}", instance_id):
        key = f"vast:{instance_id}"
    else:
        return None, False

    with _LORA_CACHE_LOCK:
        cached = _LORA_CACHE.get(key)
        if cached and time.monotonic() < cached[0]:
            return cached[1], False
        names = cached[1] if cached else None
        if key not in _LORA_PROBES and len(_LORA_PROBES) < 2:
            _LORA_PROBES.add(key)
            threading.Thread(target=_probe_loras, args=(key, instance_id, target), daemon=True).start()
        return names, key in _LORA_PROBES


def _job_params(form) -> tuple[dict, str | None]:
    """解析 ①② 的生成参数；非法返回 ({}, 错误)。"""
    lora = (form.get("lora") or LORA_PRESETS[0]["file"]).strip()
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.safetensors", lora):
        return {}, "LoRA 文件名不合法"
    preset = next((p for p in LORA_PRESETS if p["file"] == lora), LORA_PRESETS[0])

    def num(name, default, lo, hi, integer=False):
        raw = form.get(name)
        if raw in (None, ""):
            return default
        try:
            v = float(raw)
        except (TypeError, ValueError):
            raise ValueError(f"{name} 需要数字")
        if not (lo <= v <= hi):
            raise ValueError(f"{name} 超出范围（{lo}–{hi}）")
        return int(v) if integer else round(v, 3)

    try:
        params = {
            "lora": lora,
            "lora_strength": num("lora_strength", preset["strength"], 0.0, 2.0),
            "steps": num("steps", preset["steps"], 1, 100, True),
            "cfg": num("cfg", preset["cfg"], 0.0, 20.0),
            "width": num("width", preset["width"], 256, 2048, True),
            "height": num("height", preset["height"], 256, 2048, True),
        }
    except ValueError as exc:
        return {}, str(exc)
    if params["width"] % 16 or params["height"] % 16:
        return {}, "宽高需要是 16 的倍数（Qwen VAE 按 16 对齐）"
    return params, None


def _ssh(host: str, port: int, cmd: str, timeout: int = TIMEOUT) -> tuple[int, str, str]:
    p = subprocess.run(
        ["ssh", "-i", SSH_KEY, "-p", str(port), "-o", "StrictHostKeyChecking=no",
         "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
         "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2",
         *_ssh_mux_opts(),
         f"root@{host}", cmd],
        capture_output=True, text=True, timeout=timeout,
    )
    return p.returncode, p.stdout, p.stderr


def _scp_up(host: str, port: int, src: str, dst: str, timeout: int = 20) -> None:
    p = subprocess.run(
        ["scp", "-O", "-i", SSH_KEY, "-P", str(port), "-o", "StrictHostKeyChecking=no",
         "-o", "BatchMode=yes", *_ssh_mux_opts(), src, f"root@{host}:{dst}"],
        capture_output=True, text=True, timeout=timeout,
    )
    if p.returncode != 0:
        raise RuntimeError(p.stderr.strip()[:400] or "scp 上传失败")


def _hf_env() -> dict:
    env = dict(os.environ)
    for k in ("ALL_PROXY", "all_proxy"):
        env.pop(k, None)
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        env[k] = "http://127.0.0.1:7890"
    token_file = HF_TOKEN_FILE
    if token_file.is_file():
        env["HF_TOKEN"] = token_file.read_text().strip()
    return env


def _push_via_bucket(host: str, port: int, local: str, job_id: str) -> None:
    """本机→HF 桶→实例：绕开慢速直连链路。"""
    name = Path(local).name
    rel = f"in/{job_id}/{name}"
    p = subprocess.run(
        ["/root/venv/bin/hf", "buckets", "cp", local, f"{HF_BUCKET}/{rel}"],
        env=_hf_env(), capture_output=True, text=True, timeout=240,
    )
    if p.returncode != 0:
        raise RuntimeError(f"上传到桶失败: {(p.stderr or p.stdout).strip()[-300:]}")
    rc, out, err = _ssh(
        host, port,
        f"mkdir -p /root/jobs/{job_id}/in && HF_TOKEN=$(cat {HF_TOKEN_REMOTE}) "
        f"/venv/main/bin/hf buckets cp {HF_BUCKET}/{rel} /root/jobs/{job_id}/in/{name}",
        timeout=180,
    )
    if rc != 0:
        raise RuntimeError(f"实例从桶取回失败: {(err or out).strip()[-300:]}")


def _scp_down(host: str, port: int, src: str, dst: str, timeout: int = 45,
              mux_suffix: str = "") -> None:
    destination = Path(dst)
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Publish the output only after its transfer succeeds, so recovery never treats a partial file as a result.
    with tempfile.NamedTemporaryFile(dir=destination.parent, suffix=".part", delete=False) as pending:
        temporary = Path(pending.name)
    try:
        if re.search(r"[^A-Za-z0-9_./\-]", src):
            # scp 的远端路径解析不了空格/中文等字符，改用 ssh cat
            with temporary.open("wb") as stream:
                result = subprocess.run(
                    ["ssh", "-i", SSH_KEY, "-p", str(port), "-o", "StrictHostKeyChecking=no",
                     "-o", "BatchMode=yes", *_ssh_mux_opts(mux_suffix), f"root@{host}",
                     f"cat {shlex.quote(src)}"],
                    stdout=stream, stderr=subprocess.PIPE, timeout=timeout,
                )
            if result.returncode != 0:
                err = (result.stderr or b"").decode(errors="ignore").strip()
                raise RuntimeError(err[:400] or "SSH 下载失败")
        else:
            result = subprocess.run(
                ["scp", "-O", "-i", SSH_KEY, "-P", str(port), "-o", "StrictHostKeyChecking=no",
                 "-o", "BatchMode=yes", *_ssh_mux_opts(mux_suffix), f"root@{host}:{src}", str(temporary)],
                capture_output=True, text=True, timeout=timeout,
            )
            if result.returncode != 0:
                raise RuntimeError(result.stderr.strip()[:400] or "scp 下载失败")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def _remote_size(host: str, port: int, remote: str) -> int:
    try:
        rc, out, _ = _ssh(host, port, f"stat -c %s {shlex.quote(remote)} 2>/dev/null || echo 0", timeout=30)
        return int((out or "").strip().splitlines()[-1]) if rc == 0 else 0
    except Exception:  # noqa: BLE001
        return 0


def _fetch_sharded(host: str, port: int, remote: str, local: str,
                   timeout: int = 300, shards: int = SHARD_FETCH) -> None:
    """分片并行回传（默认关闭）。

    早前测得单流只有 76KB/s、8 路并行可到 495KB/s；2026-12-10 复测时单流已达
    2.6MB/s，分片全程更慢，所以 SHARD_FETCH 默认为 1 且此路径直接透传。
    做法：远端 split -n N → 本地 N 路 scp（各自 ControlPath）→ 按序拼接 → 校验大小。
    任一步失败都退回整文件单流，不丢结果。
    """
    destination = Path(local)
    if shards < 2:  # 关闭状态：零额外开销，不探测远端大小
        _scp_down(host, port, remote, str(destination), timeout=timeout)
        return
    size = _remote_size(host, port, remote)
    if size < SHARD_FETCH_MIN:
        _scp_down(host, port, remote, str(destination), timeout=timeout)
        return

    parts_prefix = f"{remote}.pz"
    rc, out, err = _ssh(
        host, port,
        f"rm -f {shlex.quote(parts_prefix)}* && "
        f"split -n {int(shards)} -d -a 2 {shlex.quote(remote)} {shlex.quote(parts_prefix)} && "
        f"ls {shlex.quote(parts_prefix)}* | wc -l",
        timeout=120,
    )
    made = 0
    if rc == 0:
        try:
            made = int((out or "").strip().splitlines()[-1])
        except Exception:  # noqa: BLE001
            made = 0
    if made < 2:
        _scp_down(host, port, remote, str(destination), timeout=timeout)
        return

    destination.parent.mkdir(parents=True, exist_ok=True)
    tmpdir = Path(tempfile.mkdtemp(dir=destination.parent, prefix=".shard-"))

    def grab(idx: int) -> Path | None:
        part = tmpdir / f"{idx:02d}"
        try:
            _scp_down(host, port, f"{parts_prefix}{idx:02d}", str(part),
                      timeout=timeout, mux_suffix=f"sh{idx:02d}")
            return part if part.is_file() else None
        except Exception:  # noqa: BLE001
            return None

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(made, SHARD_FETCH_MAX)) as pool:
            results = list(pool.map(grab, range(made)))
        if any(r is None for r in results):
            raise RuntimeError("分片回传不完整")
        pending = destination.with_name(destination.name + ".join")
        with pending.open("wb") as fh:
            for part in results:
                fh.write(part.read_bytes())
        got = pending.stat().st_size
        if size and got != size:
            pending.unlink(missing_ok=True)
            raise RuntimeError(f"拼接后大小不符 {got} != {size}")
        pending.replace(destination)
    except Exception:  # noqa: BLE001
        _scp_down(host, port, remote, str(destination), timeout=timeout)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        try:
            _ssh(host, port, f"rm -f {shlex.quote(parts_prefix)}*", timeout=60)
        except Exception:  # noqa: BLE001
            pass


def _fetch_via_bucket(host: str, port: int, remote: str, local: str, job_id: str) -> None:
    """实例→HF 桶→本机：绕开慢速直连链路（有的机器上传到本机只有 10KB/s）。"""
    rel = f"out/{job_id}/{Path(remote).name}"
    rc, out, err = _ssh(
        host, port,
        f"HF_TOKEN=$(cat {HF_TOKEN_REMOTE}) /venv/main/bin/hf buckets cp "
        f"{shlex.quote(remote)} {HF_BUCKET}/{rel}",
        timeout=180,
    )
    if rc != 0:
        raise RuntimeError(f"实例上传到桶失败: {(err or out).strip()[-300:]}")
    Path(local).parent.mkdir(parents=True, exist_ok=True)
    p = subprocess.run(
        ["/root/venv/bin/hf", "buckets", "cp", f"{HF_BUCKET}/{rel}", local],
        env=_hf_env(), capture_output=True, text=True, timeout=240,
    )
    if p.returncode != 0 or not Path(local).is_file():
        raise RuntimeError(f"从桶下载失败: {(p.stderr or p.stdout).strip()[-300:]}")


def _hf_cp(src: str, dst: str, timeout: int = 300) -> None:
    """本机 hf buckets cp。"""
    p = subprocess.run([HF_CLI, "buckets", "cp", src, dst],
                       env=_hf_env(), capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout).strip()[-300:] or "hf buckets cp 失败")


def _pod_hf_cp(host: str, port: int, src: str, dst: str, timeout: int = 300) -> None:
    """实例内 hf buckets cp（需要 HF_TOKEN_REMOTE 指向的 token 文件）。"""
    rc, out, err = _ssh(
        host, port,
        f"HF_TOKEN=$(cat {HF_TOKEN_REMOTE}) {HF_CLI_REMOTE} buckets cp "
        f"{shlex.quote(src)} {shlex.quote(dst)}",
        timeout=timeout,
    )
    if rc != 0:
        raise RuntimeError((err or out).strip()[-300:] or "实例 hf buckets cp 失败")


def _compress_for_transfer(src: Path, dst: Path) -> bool:
    """大图转 JPEG q92；失败返回 False，由调用方回退原图。"""
    if Image is None:
        return False
    try:
        with Image.open(src) as im:
            if ImageOps is not None:
                im = ImageOps.exif_transpose(im)
            if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                rgba = im.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[-1])
                im = bg
            else:
                im = im.convert("RGB")
            im.save(dst, "JPEG", quality=IMG_JPEG_QUALITY, optimize=True)
        return True
    except Exception:  # noqa: BLE001
        return False


def _stage_inputs_via_bucket(job: dict, host: str, port: int) -> None:
    """把任务内所有输入图压缩后打成一个 tar，走一次 HF 桶送到实例。"""
    job_id = job["id"]
    srcs: list[str] = []
    for it in job["items"]:
        for k in ("image", "pose_ref", "outfit_ref"):
            v = it.get(k)
            if v and v not in srcs:
                srcs.append(v)
    if not srcs:
        job["inputs_staged"] = True
        return

    stage = TMP_DIR / job_id / "upload"
    stage.mkdir(parents=True, exist_ok=True)
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for n, src in enumerate(srcs):
        p = Path(src)
        use_jpeg = (p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
                    and p.stat().st_size > IMG_COMPRESS_MIN)
        base = f"{p.stem}.jpg" if use_jpeg else p.name
        name = base if base not in used else f"{n:02d}_{base}"
        used.add(name)
        dst = stage / name
        if use_jpeg:
            if not _compress_for_transfer(p, dst):
                used.discard(name)
                name = p.name if p.name not in used else f"{n:02d}_{p.name}"
                used.add(name)
                dst = stage / name
                shutil.copy2(p, dst)
        else:
            shutil.copy2(p, dst)
        mapping[src] = name

    tar_path = TMP_DIR / job_id / "inputs.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        for name in used:
            tf.add(stage / name, arcname=name)

    rel = f"in/{job_id}/inputs.tar.gz"
    _hf_cp(str(tar_path), f"{HF_BUCKET}/{rel}")
    root = f"/root/jobs/{job_id}"
    rc, out, err = _ssh(
        host, port,
        f"mkdir -p {root}/in && rm -f /tmp/inputs.tar.gz && "
        f"HF_TOKEN=$(cat {HF_TOKEN_REMOTE}) {HF_CLI_REMOTE} buckets cp "
        f"{HF_BUCKET}/{rel} /tmp/inputs.tar.gz && "
        f"tar xzf /tmp/inputs.tar.gz -C {root}/in && ls {root}/in",
        timeout=300,
    )
    if rc != 0:
        raise RuntimeError(f"输入包下发失败: {(err or out).strip()[-300:]}")

    for it in job["items"]:
        for k in ("image", "pose_ref", "outfit_ref"):
            v = it.get(k)
            if v and v in mapping:
                it[k] = f"{root}/in/{mapping[v]}"
    job["inputs_staged"] = True


def _extract_outputs(job_id: str, local_tar: Path) -> None:
    out_dir = OUT_DIR / job_id
    out_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(local_tar) as tf:
        for m in tf.getmembers():
            if not m.isfile():
                continue
            name = Path(m.name).name
            if not name.endswith(".png"):
                continue
            f = tf.extractfile(m)
            if f is not None:
                (out_dir / name).write_bytes(f.read())
    with JOBS_LOCK:
        owner = (JOBS.get(job_id) or {}).get("owner_id")
    _invalidate_storage_cache(owner)


def _fetch_outputs_via_bucket(job: dict, host: str, port: int,
                              shards: int = SHARD_COUNT) -> dict:
    """实例打包 out/，切成 shards 片并行上传桶；本机并行下载后拼接解包。

    远端机器的国际上行常被按连接限速（实测单连接 10–15KB/s），
    分片并发是唯一能在不改产物的情况下提速的办法。
    """
    job_id = job["id"]
    root = f"/root/jobs/{job_id}"
    stats: dict[str, float] = {}
    local_tar = TMP_DIR / job_id / "outputs.tar.gz"
    part_dir = TMP_DIR / job_id / "parts"
    local_tar.parent.mkdir(parents=True, exist_ok=True)
    if part_dir.is_dir():
        for p in part_dir.glob("outputs.part.*"):
            p.unlink(missing_ok=True)
    part_dir.mkdir(parents=True, exist_ok=True)

    # 1) 打包 + 分片
    t = time.time()
    rc, out, err = _ssh(
        host, port,
        f"cd {root}/out && tar czf ../outputs.tar.gz --exclude='*.json' . && "
        f"cd .. && rm -f outputs.part.* && "
        f"split -n {shards} -d outputs.tar.gz outputs.part. && "
        f"ls outputs.part.* | wc -l",
        timeout=180,
    )
    if rc != 0:
        raise RuntimeError(f"实例打包结果失败: {(err or out).strip()[-300:]}")
    stats["pack"] = round(time.time() - t, 1)

    # 2) 并行上传
    t = time.time()
    rc, out, err = _ssh(
        host, port,
        f"cd {root} && fail=0; pids=\"\"; "
        f"for p in outputs.part.*; do "
        f"HF_TOKEN=$(cat {HF_TOKEN_REMOTE}) {HF_CLI_REMOTE} buckets cp \"$p\" "
        f"\"{HF_BUCKET}/out/{job_id}/$p\" >/dev/null 2>&1 & "
        f"pids=\"$pids $!\"; done; "
        f"for pid in $pids; do wait $pid || fail=$((fail+1)); done; "
        f"rm -f outputs.part.*; echo UPLOAD_FAIL=$fail; [ $fail -eq 0 ]",
        timeout=300,
    )
    sharded = rc == 0 and "UPLOAD_FAIL=0" in (out or "")
    if sharded:
        stats["upload"] = round(time.time() - t, 1)

        # 3) 并行下载 + 拼接
        t = time.time()
        procs = []
        for i in range(shards):
            name = f"outputs.part.{i:02d}"
            url = f"{HF_BUCKET}/out/{job_id}/{name}"
            p = subprocess.Popen([HF_CLI, "buckets", "cp", url, str(part_dir / name)],
                                 env=_hf_env(), stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
            procs.append((name, p))
        bad = []
        for name, p in procs:
            try:
                p.wait(timeout=300)
            except subprocess.TimeoutExpired:
                p.kill()
                bad.append(name)
                continue
            if p.returncode != 0 or not (part_dir / name).is_file():
                bad.append(name)
        if bad:
            raise RuntimeError(f"分片下载失败: {','.join(bad)}")
        with open(local_tar, "wb") as w:
            for i in range(shards):
                with open(part_dir / f"outputs.part.{i:02d}", "rb") as r:
                    shutil.copyfileobj(r, w)
        for p in part_dir.glob("outputs.part.*"):
            p.unlink(missing_ok=True)
        stats["download"] = round(time.time() - t, 1)
    else:
        # 分片失败：退回整包单连接（慢但稳）
        _pod_hf_cp(host, port, f"{root}/outputs.tar.gz",
                   f"{HF_BUCKET}/out/{job_id}/outputs.tar.gz")
        _hf_cp(f"{HF_BUCKET}/out/{job_id}/outputs.tar.gz", str(local_tar))
        stats["upload"] = round(time.time() - t, 1)
        stats["download"] = 0.0

    t = time.time()
    _extract_outputs(job_id, local_tar)
    stats["extract"] = round(time.time() - t, 1)
    return stats


def _log_timing(job: dict) -> None:
    try:
        TIMINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        params = job.get("params") or {}
        rec = {
            "job_id": job["id"],
            "owner_id": job.get("owner_id"),
            "platform": job.get("platform", "vast"),
            "route": job.get("route"),
            "mode": job.get("mode"),
            "steps": params.get("steps"),
            "width": params.get("width"),
            "height": params.get("height"),
            "total": job.get("timings", {}).get("total"),
            "phases": job.get("timings", {}).get("phases", {}),
            "items": job.get("timings", {}).get("items", {}),
            "items_done": {str(i): it["gen_seconds"] for i, it in enumerate(job.get("items") or [])
                           if it.get("status") == "done" and isinstance(it.get("gen_seconds"), (int, float))},
            "fetch_stats": job.get("timings", {}).get("fetch_stats"),
            "meta": job.get("meta") or {},
            "seeds": {str(i): it.get("seed_used") for i, it in enumerate(job.get("items") or [])},
            "done": job.get("done"), "failed": job.get("failed"),
        }
        with TIMINGS_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass


def _rsync_up(host: str, port: int, src: str, dst: str) -> None:
    mux = " ".join(_ssh_mux_opts())
    ssh_cmd = (f"ssh -i {SSH_KEY} -p {port} -o StrictHostKeyChecking=no "
               f"-o BatchMode=yes{' ' + mux if mux else ''}")
    p = subprocess.run(["rsync", "-a", "-e", ssh_cmd, src, f"root@{host}:{dst}"],
                       capture_output=True, text=True, timeout=1800)
    if p.returncode != 0:
        raise RuntimeError(p.stderr.strip()[:400] or "rsync 同步失败")


def prepare_generation_backend(host: str, port: int, *, autodl: bool, three_images: bool,
                               wait: int | None = None) -> str:
    """Check ComfyUI and script compatibility in one SSH session.

    wait 是「ComfyUI 该多快起来」的预期。模型还在从持久盘恢复时不能按这个期限算：
    30GB rsync 要几分钟，硬等 180 秒必然误判失败（历史 14 个任务栽在这）。
    """
    wait = COMFY_WAIT if wait is None else wait
    restore_wait = max(COMFY_RESTORE_WAIT, wait)
    scripts = f"{POSE_SKILL}/scripts"
    commands = ['probe() { curl -sf -m 3 "http://127.0.0.1:$1/system_stats" >/dev/null; }',
                'ready_port=',
                'restoring=0']
    if autodl:
        commands.append(f"if probe 8188; then ready_port=8188; else bash {shlex.quote(AUTODL_START)} </dev/null >/dev/null 2>&1 & fi")
    commands.extend([
        f'deadline=$(( $(date +%s) + {max(0, wait)} ))',
        'while [ -z "$ready_port" ]; do',
        '    if probe 8188; then ready_port=8188; break; fi',
        '    if probe 18188; then ready_port=18188; break; fi',
        f'    if [ -f {AUTODL_MODEL_FS_READY} ] && [ ! -f {AUTODL_MODEL_DST_READY} ]; then',
        '        restoring=1',
        f'        deadline=$(( $(date +%s) + {max(0, restore_wait)} ))',
        '    fi',
        '    if [ "$(date +%s)" -lt "$deadline" ]; then :; else',
        '        if [ "$restoring" = 1 ]; then exit 4; else exit 1; fi',
        '    fi',
        '    sleep 5',
        'done',
        f'if [ ! -f {scripts}/qwen_pose_test.py ]; then',
        f'    mkdir -p {POSE_SKILL} || exit 2',
        '    script_state=missing',
        f"elif ! grep -q '^def stop_comfy_prompt(' {scripts}/qwen_pose_test.py; then",
        '    script_state=old',
        'else',
        '    script_state=current',
        'fi',
    ])
    if three_images:
        commands.extend([
            f'if [ "$script_state" = current ] && {{ ! grep -q -- --outfit-ref {scripts}/run_pose_transfer.py ||',
            f'    ! grep -q images.image_3 {scripts}/qwen_pose_test.py; }}; then',
            '    script_state=three',
            'fi',
        ])
    commands.append('printf "%s %s %s\\n" "$ready_port" "$script_state" "$restoring"')
    command = "\n".join(commands)
    ssh_timeout = max(wait, restore_wait) + 90
    rc, out, err = _ssh(host, port, command, timeout=ssh_timeout)
    if rc == 255 and "timed out" in err.lower():
        rc, out, err = _ssh(host, port, command, timeout=ssh_timeout)
    if rc == 255:
        raise RuntimeError("连接生成后端失败：" + err.strip()[:200])
    if rc == 2:
        raise RuntimeError("无法创建远端生成脚本目录")
    if rc == 4:
        raise RuntimeError(
            f"生成后端正在从持久盘恢复模型（约 30GB），已等待 {restore_wait} 秒仍未完成。"
            "首次开机后调用一次即可，之后再生成会走已恢复的副本；"
            "若长时间不变，去实例上看 /root/restore_fs.log")
    if rc != 0 or not out.strip():
        raise RuntimeError(
            f"ComfyUI 未就绪：等待 {wait} 秒后 8188/18188 仍不可达。"
            "实例刚启动时要等约 1 分钟；若一直这样，去实例上看 /root/comfy.log")
    result = re.fullmatch(r"(8188|18188) (current|missing|old|three)(?: ([01]))?",
                          out.strip().splitlines()[-1])
    if not result:
        raise RuntimeError("生成后端未返回有效的环境检查结果")
    comfy_port, script_state, _restoring = result.groups()
    _restoring = _restoring or "0"
    if script_state == "missing":
        _rsync_up(host, port, f"{POSE_SKILL}/", f"{POSE_SKILL}/")
    else:
        updates = {
            "old": ("run_pose_transfer.py", "run_wan_i2v.py", "qwen_pose_test.py"),
            "three": ("run_pose_transfer.py", "qwen_pose_test.py"),
        }
        for name in updates.get(script_state, ()):
            _rsync_up(host, port, f"{scripts}/{name}", f"{scripts}/{name}")
    return f"http://127.0.0.1:{comfy_port}"


# ---------- 任务规划 ----------

def plan_items(route: str, images: list[str], prompt_text: str, pose: str | None) -> list[dict]:
    prompts = [ln.strip() for ln in prompt_text.splitlines() if ln.strip()]
    if route == "t2i":
        if images:
            raise ValueError("纯提示词路线不接受图片")
        if not prompts:
            raise ValueError("请至少写一行提示词")
        return [{"prompt": p} for p in prompts]
    if route == "edit":
        if not images:
            raise ValueError("改图路线需要至少一张图片")
        if not prompts:
            raise ValueError("请至少写一行提示词")
        return [{"prompt": p, "image": img} for img in images for p in prompts]
    if route == "pose":
        # 路线③ 用脚本内置的固定配方提示词，不接受用户提示词；一次只出一张
        if len(images) != 2:
            raise ValueError("姿势迁移需要恰好 2 张图：人物主图 + 姿势参考（3D 人偶渲染）")
        return [{"image": images[0], "pose_ref": images[1]}]
    if route == "vnccs":
        if not images:
            raise ValueError("姿势库路线需要 1 张人物图")
        if not pose:
            raise ValueError("请选择姿势")
        return [{"prompt": p, "image": images[0], "pose": pose} for p in (prompts or [""])]
    raise ValueError("未知路线")


# ---------- 远端执行 ----------

def build_command(route: str, job_id: str, idx: int, item: dict, seed: int,
                  comfy_url: str = "http://127.0.0.1:8188",
                  py: str = REMOTE_PY,
                  comfy_dir: str = REMOTE_COMFY,
                  vnccs_lib: str = REMOTE_VNCCS_LIB,
                  params: dict | None = None) -> str:
    root = f"/root/jobs/{job_id}"
    out = f"{root}/out/{idx:02d}.png"
    name = f"{job_id}_{idx:02d}"
    q = shlex.quote
    env = f"COMFYUI_URL={comfy_url}"
    if route in SCRIPTED_CANCEL_ROUTES:
        env += f" IMGGEN_CANCEL_FILE={q(root + '/.cancel')}"
    mk = f"mkdir -p {root}/in {root}/out {root}/vnccs && cd {POSE_SKILL} && {env}"

    p = params or {}
    lora_raw = p.get("lora")
    if lora_raw is None:
        lora_raw = LORA
    lora_strength = p.get("lora_strength", 1.0)
    lora_arg = (f" --lora {q(lora_raw)} --lora-strength {lora_strength}" if lora_raw else "")
    steps = p.get("steps", DEFAULT_STEPS)
    cfg = p.get("cfg", DEFAULT_CFG)
    original = not p.get("width") and not p.get("height")
    width = p.get("width") or DEFAULT_W
    height = p.get("height") or DEFAULT_H
    size_args = "" if original else f" --width {width} --height {height}"
    tw = 1152 if original else width
    th = 1536 if original else height
    model = p.get("model") or ""
    model_arg = f" --model {q(model)}" if model else ""
    sampler = p.get("sampler") or "er_sde"
    scheduler = p.get("scheduler") or "beta"
    batch = int(p.get("batch") or 1)
    batch_arg = f" --batch {batch}" if batch > 1 and route in ("t2i", "compose_none") else ""

    if route == "i2v":
        if p.get("video_model") not in (None, "minimax"):
            raise ValueError("当前仅支持 MiniMax H3 视频生成")
        default_width, default_height = VIDEO_SIZES["448p"]["landscape"]
        vw = p.get("width") or default_width
        vh = p.get("height") or default_height
        vsteps = int(p.get("steps") or MINIMAX_VIDEO_STEPS["448p"][0])
        frames = int(p.get("length") or 73)
        image_arg = f" --image {q(item['image'])}" if item.get("image") else ""
        end_arg = f" --end-image {q(item['end_image'])}" if item.get("end_image") else ""
        video_prompt = item["prompt"]
        if item.get("negative"):
            video_prompt += "\n\nAvoid: " + item["negative"]
        runner = q(MINIMAX_REMOTE_PY)
        return (f"{mk} test -x {runner} && COMFYUI_URL={comfy_url} {runner} {q(MINIMAX_REMOTE_WORKER)}"
                f"{image_arg}{end_arg} --prompt {q(video_prompt)}"
                f" --out {root}/out/{idx:02d}.webm --width {vw} --height {vh}"
                f" --seed {seed} --steps {vsteps} --frames {frames} --cancel-file {q(root + '/.cancel')}")
    if route == "t2i":
        return (f"{mk} {py} scripts/qwen_pose_test.py --mode t2i --name {name}"
                f" --prompt {q(item['prompt'])} --seed {seed} --out {out}"
                f" --steps {steps} --cfg {cfg} --sampler {sampler} --scheduler {scheduler}"
                f" --width {tw} --height {th}"
                f"{lora_arg}{model_arg}{batch_arg}")
    if route == "edit":
        if item.get("pose_ref"):
            outfit_arg = f" --outfit-ref {q(item['outfit_ref'])}" if item.get("outfit_ref") else ""
            return (f"{mk} {py} scripts/run_pose_transfer.py --pose-ref {q(item['image'])} --char {q(item['pose_ref'])}"
                    f" --prompt {q(item['prompt'])} --seed {seed} --out {out} --name {name}"
                    f" --steps {steps} --cfg {cfg} --sampler {sampler} --scheduler {scheduler}"
                    f"{lora_arg if lora_raw else ' --lora='}{model_arg}{outfit_arg}")
        return (f"{mk} {py} scripts/qwen_pose_test.py --mode edit --name {name}"
                f" --input {q(item['image'])} --prompt {q(item['prompt'])} --seed {seed} --out {out}"
                f" --steps {steps} --cfg {cfg} --sampler {sampler} --scheduler {scheduler}"
                f"{size_args}"
                f"{lora_arg}{model_arg}")
    # The specialized workflows use their script defaults unless the Turbo LoRA was selected.
    pose_sampling = ""
    if lora_raw == TURBO_IMAGE_LORA and (route == "faceswap" or
                                         (route == "compose_both" and item.get("smart_pose"))):
        pose_sampling = f" --steps {steps} --cfg {cfg} --sampler {sampler} --scheduler {scheduler}{lora_arg}"
    if route == "faceswap":
        return (f"{mk} {py} scripts/run_pose_transfer.py"
                f" --pose-ref {q(item['pose_ref'])} --char {q(item['image'])}"
                f" --prompt {q(item.get('prompt') or _faceswap_prompt())} --seed {seed} --out {out} --name {name}"
                f"{model_arg}{pose_sampling}")
    if route == "compose_both":
        negative = item.get("negative")
        neg_arg = f" --negative={q(negative)}" if negative else ""
        if negative and not pose_sampling:
            neg_arg += f" --cfg {COMPOSE_BOTH_NEGATIVE_CFG}"
        prompt = item["prompt"] if item.get("smart_pose") else pose_transfer_prompt(
            item.get("prompt", ""), item.get("identity_label", ""), item.get("pose_label", ""))
        outfit_arg = f" --outfit-ref {q(item['outfit_ref'])}" if item.get("outfit_ref") else ""
        return (f"{mk} {py} scripts/run_pose_transfer.py"
                f" --pose-ref {q(item['pose_ref'])} --char {q(item['image'])}"
                f" --prompt {q(prompt)}"
                f" --seed {seed} --out {out} --name {name}{model_arg}{pose_sampling}{neg_arg}{outfit_arg}")
    if route == "compose_reference":
        prompt = item["prompt"]
        references = [(number, item[key]) for number, key in enumerate(("image", "pose_ref", "outfit_ref"), 1)
                      if item.get(key)]
        files = [file for _, file in references]
        negative = item.get("negative")
        neg_arg = f" --negative={q(negative)}" if negative else ""
        sampling = f" --seed {seed} --out {out} --name {name} --steps {steps} --cfg {cfg} --sampler {sampler} --scheduler {scheduler}"
        if any(slot != index for index, (slot, _) in enumerate(references, 1)):
            labels = "、".join(f"图{slot}（<image {index}>）" for index, (slot, _) in enumerate(references, 1))
            prompt = f"本次提供的参考图对应关系：{labels}。\n" + prompt
        if len(files) >= 2:
            third = f" --outfit-ref {q(files[2])}" if len(files) == 3 else ""
            return (f"{mk} {py} scripts/run_pose_transfer.py --pose-ref {q(files[0])} --char {q(files[1])}"
                    f" --prompt {q(prompt)}{sampling}{lora_arg if lora_raw else ' --lora='}{model_arg}{neg_arg}{third}")
        return (f"{mk} {py} scripts/qwen_pose_test.py --mode edit --input {q(files[0])}"
                f" --prompt {q(prompt)}{sampling}{size_args}{lora_arg}{model_arg}{neg_arg}")
    if route == "compose_identity":
        neg_arg = f" --negative {q(item['negative'])}" if item.get("negative") else ""
        return (f"{mk} {py} scripts/qwen_pose_test.py --mode edit --name {name}"
                f" --input {q(item['image'])}"
                f" --prompt {q(compose_prompt(True, False, item.get('prompt', ''), item.get('identity_label', '')))}"
                f" --seed {seed} --out {out} --steps {steps} --cfg {COMPOSE_IDENTITY_CFG}"
                f" --sampler {sampler} --scheduler {scheduler}"
                f" --lora qwen21-nsfw-image-edit.safetensors --lora-strength 0.5{model_arg}{neg_arg}")
    if route == "compose_pose":
        return (f"{mk} {py} scripts/qwen_pose_test.py --mode edit --name {name}"
                f" --input {q(item['pose_ref'])}"
                f" --prompt {q(compose_prompt(False, True, item.get('prompt', ''), '', item.get('pose_label', '')))}"
                f" --seed {seed} --out {out} --steps {steps} --cfg 2.5"
                f" --sampler {sampler} --scheduler {scheduler}"
                f" --lora qwen21-nsfw-image-edit.safetensors --lora-strength 0.5{model_arg}")
    if route == "compose_none":
        neg_arg = f" --negative {q(item['negative'])}" if cfg > 1.0 and item.get("negative") else ""
        return (f"{mk} {py} scripts/qwen_pose_test.py --mode t2i --name {name}"
                f" --prompt {q(item.get('prompt', ''))} --seed {seed} --out {out}"
                f" --steps {steps} --cfg {cfg} --sampler {sampler} --scheduler {scheduler}"
                f" --width {tw} --height {th}"
                f"{lora_arg}{model_arg}{batch_arg}{neg_arg}")
    if route == "pose":
        content = (item.get("post_content") or "").strip()
        if not content:
            # 不传 --prompt：使用脚本内置的固定配方（replace the pose of <image 2> ...）
            return (f"{mk} {py} scripts/run_pose_transfer.py"
                    f" --char {q(item['image'])} --pose-ref {q(item['pose_ref'])}"
                    f" --seed {seed} --out {out} --name {name}{model_arg}")
        # 两段式：③ 先迁移姿势，再用 ② 的 Edit LoRA 改内容
        pose_out = f"{root}/out/{idx:02d}_pose.png"
        base = (f"{mk} {py} scripts/run_pose_transfer.py"
                f" --char {q(item['image'])} --pose-ref {q(item['pose_ref'])}"
                f" --seed {seed} --out {pose_out} --name {name}{model_arg}")
        edit = (f"cd {POSE_SKILL} && {env} {py} scripts/qwen_pose_test.py --mode edit"
                f" --name {name}_content --input {pose_out} --prompt {q(content)}"
                f" --seed {seed} --out {out} --steps 20 --cfg 3"
                f" --sampler {sampler} --scheduler {scheduler}"
                f" --lora qwen21-nsfw-image-edit.safetensors --lora-strength 0.8{model_arg}")
        return f"{base} && {edit}"
    if route == "vnccs":
        venv = (f"COMFY={comfy_dir} VNCCS_POSELIB={vnccs_lib}"
                f" VNCCS_UI_OUT={root}/vnccs {env}")
        return (f"mkdir -p {root}/in {root}/out {root}/vnccs && cd {POSE_SKILL} && {venv}"
                f" {py} scripts/run_vnccs_ui.py"
                f" --pose {q(item['pose'])} --char {q(item['image'])}"
                f" --prompt {q(item['prompt'])} --timeout 900"
                f" && f=$(ls -t {root}/vnccs/result_*.png 2>/dev/null | head -1)"
                f" && [ -n \"$f\" ] && cp \"$f\" {out}")
    raise ValueError("未知路线")


WEBP_QUALITY = 90


def _remote_to_webp(host: str, port: int, remote_png: str, py: str = REMOTE_PY,
                    quality: int = WEBP_QUALITY) -> str | None:
    """在远端把 PNG 转成 WebP，返回远端 webp 路径；失败返回 None。

    AutoDL 的国际上行被限速到约 17KB/s，1.1MB 的 PNG 要传 65 秒；
    同画质的 WebP 只有约 70KB，回传约 4 秒。
    """
    if not remote_png.endswith(".png"):
        return None
    remote_webp = remote_png[:-4] + ".webp"
    script = (
        "from PIL import Image; "
        f"im = Image.open({remote_png!r}).convert('RGB'); "
        f"im.save({remote_webp!r}, 'WEBP', quality={int(quality)}, method=6)"
    )
    cmd = (f"{py} -c {shlex.quote(script)} && "
           f"test -s {remote_webp} && echo IMGGEN_WEBP_OK")
    try:
        rc, out, _ = _ssh(host, port, cmd, timeout=120)
    except Exception:  # noqa: BLE001
        return None
    if rc == 0 and "IMGGEN_WEBP_OK" in (out or ""):
        return remote_webp
    return None


def _fetch_webp_stream(host: str, port: int, remote_png: str, local: Path,
                       py: str = REMOTE_PY, quality: int = WEBP_QUALITY) -> bool:
    """一条 SSH 里转码并直接把 WebP 吐回本地，省掉一次连接 + 一次 scp。

    原来分两步：先 ssh 让远端转 WebP（约 1.0 秒，主要是再起一个 python），
    再 scp 把文件拉回来（约 1.5–2.0 秒）。两次都要付连接的启动成本，
    而实测复用后的单次 SSH 仍有 0.5 秒固定开销。

    合并成 `python 转码 && cat 文件` 后只剩一次连接：转码（约 0.4 秒）
    + 传 100–150KB（几十毫秒）。失败一律返回 False 由调用方走原路径，
    所以这不是唯一通路，只是快路径。

    为什么用 subprocess 而不是 _ssh：产物是二进制，text=True 会把它
    当 UTF-8 解码，坏一个字节就整张图废掉。
    """
    if not remote_png.endswith(".png"):
        return False
    remote_webp = remote_png[:-4] + ".webp"
    script = (
        "from PIL import Image; "
        f"im = Image.open({remote_png!r}).convert('RGB'); "
        f"im.save({remote_webp!r}, 'WEBP', quality={int(quality)}, method=4)"
    )
    cmd = (f"{py} -c {shlex.quote(script)} && test -s {remote_webp} && "
           f"cat {shlex.quote(remote_webp)}")
    local.parent.mkdir(parents=True, exist_ok=True)
    pending = local.with_name(local.name + ".part")
    try:
        with pending.open("wb") as fh:
            p = subprocess.run(
                ["ssh", "-i", SSH_KEY, "-p", str(port),
                 "-o", "StrictHostKeyChecking=no", "-o", "BatchMode=yes",
                 "-o", "ConnectTimeout=15", *_ssh_mux_opts(),
                 f"root@{host}", cmd],
                stdout=fh, stderr=subprocess.PIPE, timeout=180,
            )
        if p.returncode != 0 or not pending.is_file() or pending.stat().st_size < 1000:
            pending.unlink(missing_ok=True)
            return False
        pending.replace(local)
        return True
    except Exception:  # noqa: BLE001
        pending.unlink(missing_ok=True)
        return False


GEN_DONE_MARK = ".done"
GEN_LOG = "gen.log"
GEN_POLL = float(os.environ.get("GEN_POLL", "1"))


def _ssh_mux_path() -> str | None:
    """当前 ControlPath 模板；未启用复用或目录不可写时为 None。"""
    try:
        SSH_MUX_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(SSH_MUX_DIR, 0o700)
    except OSError:
        return None
    return f"{SSH_MUX_DIR}/%C"


def _ssh_reset_master(host: str, port: int) -> None:
    """丢掉这条目标的主连接。

    隧道闪断后 ControlMaster 的 socket 会变成僵尸：连接还在、数据不通，
    后续 ssh 连到它会一直卡住（实测卡满 45 秒超时，还留下过 25 分钟不退的进程）。
    失败一次就把它关掉，下次调用会重新建，而不是继续等一个死连接。
    """
    path = _ssh_mux_path() if SSH_MUX else None
    if not path:
        return
    try:
        subprocess.run(
            ["ssh", "-O", "exit", "-i", SSH_KEY, "-p", str(port),
             "-o", "StrictHostKeyChecking=no", "-o", f"ControlPath={path}",
             f"root@{host}"],
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def _remote_gen_alive(host: str, port: int, tag: str) -> bool | None:
    """远端是否还有带 tag 的生成进程。None 表示连问都问不到（链路不通）。"""
    try:
        _, out, _ = _ssh(
            host, port,
            f"pgrep -f {shlex.quote(tag)} >/dev/null 2>&1 && echo YES || echo NO",
            timeout=25)
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = (out or "")
    if "YES" in text:
        return True
    if "NO" in text:
        return False
    return None


def _detach_launch_line(marker_dir: str, command: str, tag: str = "") -> str:
    """拼出「启动即返回」的远端命令行。

    两个必须小心的地方，都踩过：
    1. 命令要裹进子 shell。命令自己调 exit 时，exit 只会退出子 shell，
       后面的 echo $? 仍然会执行；否则 .done 永远不落盘，轮询一直等到超时。
    2. & 只能绑定 setsid 这一条命令。写成 `a && b && setsid ... &` 时，
       & 作用于整条 && 链，ssh 会等整条链跑完才返回，分离就白做了
       （实测：25 秒的命令 launch 花了 27.4 秒）。所以用 ; 分隔。
    """
    q = shlex.quote
    done = f"{marker_dir}/{GEN_DONE_MARK}"
    logfile = f"{marker_dir}/{GEN_LOG}"
    # tag 让「这个任务是否已经在跑」可以用 pgrep 判断（cmdline 里带着它），
    # 启动超时后据此决定是重试还是接着等，避免两次启动、两个 GPU 任务抢显存。
    mark = f": {tag}; " if tag else ""
    inner = f"{mark}( {command} ); echo $? > {q(done)}"
    return (f"mkdir -p {q(marker_dir)} || exit 3; rm -f {q(done)}; "
            f"setsid nohup bash -c {q(inner)} > {q(logfile)} 2>&1 < /dev/null & "
            f"echo launched")


def _run_detached(host: str, port: int, command: str, marker_dir: str,
                  timeout: int, job: dict | None = None,
                  poll: float | None = None) -> tuple[int, str]:
    """把远端命令放进独立会话执行，然后轮询退出码，而不是阻塞等它。

    原来是一次阻塞 ssh（timeout=1380）：跨境链路抖一下 subprocess 就返回非零，
    任务判失败，可 GPU 其实已经把图算完了，结果白扔。

    分离执行后每次轮询都是独立的短请求，抖动只损失一个轮询周期；
    gunicorn 重启也不会杀掉远端进程，结果还能捞回来。

    取消不用改：远端脚本自己检查 IMGGEN_CANCEL_FILE(.cancel)，与会话无关。
    """
    tag = f"imggen-gen-{Path(marker_dir).name}"
    launch = _detach_launch_line(marker_dir, command, tag)
    t_launch = time.time()
    try:
        rc, out, err = _ssh(host, port, launch, timeout=45)
    except subprocess.TimeoutExpired:
        # 主连接多半已经是僵尸（隧道刚断过）。先丢掉它，再确认任务是不是其实起来了，
        # 起来了就直接进入轮询——绝不能再启一次，否则两个 GPU 任务抢显存。
        _ssh_reset_master(host, port)
        alive = _remote_gen_alive(host, port, tag)
        if alive is None:
            raise RuntimeError("启动生成任务超时：链路不稳定，请稍后重试") from None
        if alive:
            rc = 0
        else:
            try:
                rc, out, err = _ssh(host, port, launch, timeout=45)
            except subprocess.TimeoutExpired:
                raise RuntimeError("启动生成任务超时：链路不稳定，请稍后重试") from None
    if rc != 0:
        raise RuntimeError("无法在生成后端启动任务：" + (err or out).strip()[:200])
    mark_timing(job, "launch", time.time() - t_launch)

    q = shlex.quote
    done = f"{marker_dir}/{GEN_DONE_MARK}"
    logfile = f"{marker_dir}/{GEN_LOG}"
    interval = GEN_POLL if poll is None else poll
    deadline = time.time() + timeout
    polls = 0
    while time.time() < deadline:
        time.sleep(interval)
        if job is not None and job.get("cancel"):
            return 130, ""
        polls += 1
        try:
            # 远端自己先等最多 3 秒再回报：一次 SSH 覆盖多个轮询周期，
            # 既省往返，又让「.done 刚写出」到「我们知道」只差 0.25 秒。
            # 原来只 cat 一次、外层每 3 秒问一次，平均白等 1.5 秒、最坏 3 秒。
            probe_rc, status_out, _ = _ssh(
                host, port,
                f"for _i in 1 2 3 4 5 6 7 8 9 10 11 12; do [ -s {q(done)} ] && break; sleep 0.25; done; "
                f"cat {q(done)} 2>/dev/null || echo RUNNING", timeout=25)
        except (OSError, subprocess.TimeoutExpired):
            _ssh_reset_master(host, port)   # 抖动：换一条新连接，下一轮接着问
            continue
        if probe_rc == 255:                 # 连接层错误也换连接，不算任务失败
            _ssh_reset_master(host, port)
            continue
        tail = (status_out or "").strip().splitlines()
        code = tail[-1].strip() if tail else ""
        if code == "RUNNING":
            continue
        try:
            status = int(code)
        except ValueError:
            continue
        mark_timing(job, "wait", time.time() - t_launch)
        mark_timing(job, "polls", polls)
        # 成功时不拉日志：那段 tail 只是给失败信息用的，每次白花一个往返。
        log = ""
        if status != 0:
            try:
                _, log, _ = _ssh(host, port, f"tail -c 4000 {q(logfile)} 2>/dev/null", timeout=25)
            except (OSError, subprocess.TimeoutExpired):
                log = ""
        return status, (log or "")
    raise RuntimeError(f"生成超时（{timeout} 秒）：远端仍在执行，结果可能稍后出现在 out/")


def _fetch_outputs(job: dict, idx: int, host: str, port: int,
                   py: str = REMOTE_PY, batch: int = 1) -> Path | list[Path]:
    """把远端已生成的结果取回本地（只取，不生成）。

    从 run_item 里拆出来，让「重启后补取」也能复用同一套 WebP 转换与分片逻辑，
    不必为了捞一张已经算好的图再跑一遍生成。
    """
    job_id = job["id"]
    root = f"/root/jobs/{job_id}"
    platform = job.get("platform", "vast")

    if batch > 1:
        locals_ = []
        for j in range(batch):
            remote = (f"{root}/out/{idx:02d}.png" if j == 0
                      else f"{root}/out/{idx:02d}_{j}.png")
            local = OUT_DIR / job_id / f"{j:02d}.png"
            if platform == "autodl":
                remote_webp = _remote_to_webp(host, port, remote, py)
                if remote_webp:
                    webp_local = OUT_DIR / job_id / f"{j:02d}.webp"
                    try:
                        _fetch_sharded(host, port, remote_webp, str(webp_local), timeout=300)
                        if webp_local.is_file() and webp_local.stat().st_size > 1000:
                            locals_.append(webp_local)
                            continue
                        webp_local.unlink(missing_ok=True)
                    except Exception:  # noqa: BLE001
                        webp_local.unlink(missing_ok=True)
            _fetch_sharded(host, port, remote, str(local), timeout=300)
            locals_.append(local)
        return locals_

    ext = ".webm" if job.get("route") == "i2v" else ".png"
    remote_out = f"{root}/out/{idx:02d}{ext}"
    local = OUT_DIR / job_id / f"{idx:02d}{ext}"
    try:
        if platform == "autodl":
            # AutoDL 上行只有约 17KB/s，先转 WebP 再回传（体积约降 94%）
            if ext == ".png":
                # 快路径：一条 SSH 内完成「转码 + 回传」，省掉两次连接开销。
                t_conv = time.time()
                webp_local = OUT_DIR / job_id / f"{idx:02d}.webp"
                if _fetch_webp_stream(host, port, remote_out, webp_local, py):
                    mark_timing(job, "convert", time.time() - t_conv)
                    return webp_local
                remote_webp = _remote_to_webp(host, port, remote_out, py)
                mark_timing(job, "convert", time.time() - t_conv)
                if remote_webp:
                    webp_local = OUT_DIR / job_id / f"{idx:02d}.webp"
                    try:
                        t_scp = time.time()
                        _fetch_sharded(host, port, remote_webp, str(webp_local), timeout=300)
                        mark_timing(job, "scp", time.time() - t_scp)
                        if webp_local.is_file() and webp_local.stat().st_size > 1000:
                            return webp_local
                        webp_local.unlink(missing_ok=True)
                    except Exception:  # noqa: BLE001
                        webp_local.unlink(missing_ok=True)
            _fetch_sharded(host, port, remote_out, str(local), timeout=300)
        else:
            # 结果图通常 1MB+，直连必定超时，直接走桶
            _fetch_via_bucket(host, port, remote_out, str(local), job_id)
    except Exception:  # noqa: BLE001
        if platform == "autodl":
            raise
        _fetch_via_bucket(host, port, remote_out, str(local), job_id)
    return local


def _item_batch(job: dict) -> int:
    batch = int((job.get("params") or {}).get("batch") or 1)
    if job.get("platform") != "autodl" or job.get("route") not in ("t2i", "compose_none"):
        batch = 1
    return max(1, min(batch, len(job.get("items") or [1])))


def run_item(job: dict, idx: int, item: dict, seed: int, host: str, port: int,
             comfy_url: str = "http://127.0.0.1:8188",
             py: str = REMOTE_PY, fetch: bool = True,
             comfy_dir: str = REMOTE_COMFY,
             vnccs_lib: str = REMOTE_VNCCS_LIB) -> Path | str:
    job_id = job["id"]
    root = f"/root/jobs/{job_id}"
    platform = job.get("platform", "vast")

    upload_dir = TMP_DIR / job_id / "upload"

    def _shrink_for_upload(src: str) -> str:
        """AutoDL 上行只有 26–31KB/s，先把大图转 JPEG q92 再传。

        实测（同一张 704×1504 原图）：PNG 696KB 要传 22–27 秒，
        转 JPEG 后 136KB 只用 7 秒。而生成本身只要 6–10 秒 ——
        也就是说原图上传比算图还慢，用户看到的「38 秒」里 26 秒是在传文件。

        只转照片类格式、且只在超过 256KB 时转：小图省不下什么，
        转一次还要 0.1–0.3 秒的编码时间。带透明通道的图会被拍平到白底，
        这与走 HF 桶的那条路径行为一致（那边早就在这么做了）。
        """
        p = Path(src)
        try:
            if p.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
                return src
            if p.stat().st_size <= IMG_COMPRESS_MIN:
                return src
            upload_dir.mkdir(parents=True, exist_ok=True)
            dst = upload_dir / (p.stem + ".jpg")
            if dst.is_file() and dst.stat().st_mtime >= p.stat().st_mtime:
                return str(dst)          # 同一次任务里重复用到同一张，不重复转
            if not _compress_for_transfer(p, dst):
                return src
            if dst.stat().st_size >= p.stat().st_size:
                dst.unlink(missing_ok=True)
                return src               # 转完反而更大（少见），用原图
            return str(dst)
        except OSError:
            return src

    def _put(src: str) -> str:
        name = Path(src).name
        if platform == "autodl":
            # 该后端没有 HF 桶客户端，直接 scp；目录由调用方一次性建好
            _scp_up(host, port, src, f"{root}/in/", timeout=180)
        elif Path(src).stat().st_size > DIRECT_MAX:
            # 直连只有 5–12KB/s，大文件直接走桶
            _push_via_bucket(host, port, src, job_id)
        else:
            try:
                _scp_up(host, port, src, f"{root}/in/", timeout=15)
            except Exception:  # noqa: BLE001
                _push_via_bucket(host, port, src, job_id)
        return f"{root}/in/{name}"

    if not job.get("inputs_staged"):
        if platform == "autodl":
            _ssh(host, port, f"mkdir -p {root}/in {root}/out", timeout=60)
        t_upload = time.time()
        for key in ("image", "pose_ref", "outfit_ref", "end_image"):
            if item.get(key):
                item[key] = _put(_shrink_for_upload(item[key]))
        mark_timing(job, "upload", time.time() - t_upload)

    interruptible = job.get("route") in SCRIPTED_CANCEL_ROUTES
    if interruptible:
        with JOBS_LOCK:
            if job.get("cancel"):
                raise InterruptedError("生成任务已取消")
            GENERATION_WORKERS[job_id] = (host, port, comfy_dir)
    command_params = job.get("params") or {}
    is_video = job["route"] == "i2v"
    try:
        rc, out = _run_detached(
            host, port,
            build_command(job["route"], job_id, idx, item, seed, comfy_url, py,
                          comfy_dir, vnccs_lib, params=command_params),
            root, timeout=1380 if is_video else TIMEOUT, job=job)
    finally:
        if interruptible:
            with JOBS_LOCK:
                GENERATION_WORKERS.pop(job_id, None)
    if interruptible and (rc == 130 or job.get("cancel")):
        job["cancel"] = True
        raise InterruptedError("生成任务已取消")
    if rc != 0:
        detail = "\n".join(
            ln for ln in (out or "").splitlines()
            if "Welcome to vast.ai" not in ln
            and not ln.lstrip().startswith(("Have fun!", "AI agents:"))
        ).strip()
        raise RuntimeError(detail[-800:] or
                           f"生成失败（rc={rc}）：实例可能已停机"
                           f"或生成引擎报错，详情见 /root/jobs/{job_id}/{GEN_LOG}")

    if _item_batch(job) > 1:
        return _fetch_outputs(job, idx, host, port, py, batch=_item_batch(job))

    if not fetch:
        ext = ".webm" if job.get("route") == "i2v" else ".png"
        remote_out = f"{root}/out/{idx:02d}{ext}"
        rc2, _, _ = _ssh(host, port, f"test -s {remote_out}", timeout=60)
        if rc2 != 0:
            raise RuntimeError("生成命令返回成功，但远端没有输出文件")
        return remote_out

    return _fetch_outputs(job, idx, host, port, py)


# ---------- worker ----------

def _run_job(job_id: str) -> None:
    job = JOBS[job_id]
    platform = job.get("platform", "vast")
    if job.get("cancel"):
        job["status"] = "canceled"
        job["error"] = "已取消"
        _save_jobs()
        return
    t0 = time.time()
    job["gen_started_at"] = datetime.now().isoformat(timespec="seconds")
    job["timings"] = {"phases": {}, "items": {}}

    def phase(name: str, started: float) -> None:
        job["timings"]["phases"][name] = round(time.time() - started, 1)

    def record_gpu(host: str, port: int) -> None:
        """记下本次用的什么卡。

        为什么要记：同参数同尺寸的任务从 25s 变成 38s 时，第一件要排的就是
        “是不是换了卡”。不记录就只能猜。AutoDL 关机再开会重新分配实例，
        卡型可能变；隧道地址是固定的，从 instance 字段看不出来。

        失败就跳过：这台机器没 nvidia-smi 或 SSH 超时都不应影响出图。
        """
        try:
            rc, out, _err = _ssh(
                host, port,
                "nvidia-smi --query-gpu=name,memory.total,clocks.max.sm,clocks.sm,"
                "temperature.gpu,utilization.gpu --format=csv,noheader | head -1",
                timeout=15)
            line = (out or "").strip().splitlines()[0] if (out or "").strip() else ""
            if rc == 0 and line:
                parts = [p.strip() for p in line.split(",")]
                job["timings"]["gpu"] = {
                    "name": parts[0] if len(parts) > 0 else "",
                    "vram": parts[1] if len(parts) > 1 else "",
                    "clock_max": parts[2] if len(parts) > 2 else "",
                    "clock_now": parts[3] if len(parts) > 3 else "",
                    "temp": parts[4] if len(parts) > 4 else "",
                    "util": parts[5] if len(parts) > 5 else "",
                }
        except Exception:  # noqa: BLE001
            pass

    try:
        t = time.time()
        if platform == "autodl":
            cfg = autodl_config()
            host, port = cfg["host"], cfg["port"]
            py = AUTODL_PY
            comfy_dir = AUTODL_COMFY
            vnccs_lib = AUTODL_VNCCS_LIB
        else:
            host, port = ssh_target(job["instance"])
            py = REMOTE_PY
            comfy_dir = REMOTE_COMFY
            vnccs_lib = REMOTE_VNCCS_LIB
        three_images = any(item.get("image") and item.get("pose_ref") and item.get("outfit_ref") for item in job["items"])
        comfy_url = prepare_generation_backend(host, port, autodl=platform == "autodl", three_images=three_images)
        phase("prepare", t)
        record_gpu(host, port)
    except Exception as exc:  # noqa: BLE001
        job["status"] = "canceled" if job.get("cancel") else "failed"
        job["error"] = "已取消" if job.get("cancel") else str(exc)[:300]
        job["timings"]["total"] = round(time.time() - t0, 1)
        _log_timing(job)
        _save_jobs()
        return

    # 输入打包：远端走一次 HF 桶；失败自动回退到逐张传输
    job["inputs_staged"] = False
    t = time.time()
    if platform != "autodl":
        try:
            _stage_inputs_via_bucket(job, host, port)
        except Exception as exc:  # noqa: BLE001
            job["inputs_error"] = str(exc)[:200]
            job["inputs_staged"] = False
    phase("inputs", t)

    # 输出打包：生成完一次性 tar 回传，避免逐张付桶延迟
    batch_outputs = platform != "autodl"
    job["batch_fetch"] = batch_outputs

    t_gen = time.time()
    batch = int((job.get("params") or {}).get("batch") or 1)
    if platform != "autodl" or job.get("route") not in ("t2i", "compose_none"):
        batch = 1
    batch = max(1, min(batch, len(job["items"])))
    for idx, item in enumerate(job["items"]):
        if job.get("cancel"):
            break
        if batch > 1:
            seed = job["seed"] if job["seed_mode"] == "fixed" else random.randint(1, 2**31 - 1)
            t_item = time.time()
            try:
                files = run_item(job, 0, job["items"][0], seed, host, port, comfy_url, py,
                                 fetch=True, comfy_dir=comfy_dir, vnccs_lib=vnccs_lib)
                if not isinstance(files, list):
                    files = [files]
                for j, it in enumerate(job["items"]):
                    if j < len(files):
                        it["status"] = "done"
                        it["file"] = f"{job_id}/{Path(files[j]).name}"
                        it["seed_used"] = seed
                        it["gen_seconds"] = round((time.time() - t_item) / max(1, len(files)), 1)
                        it["finished_at"] = datetime.now().isoformat(timespec="seconds")
                        it.pop("error", None)
                    else:
                        it["status"] = "failed"
                        it["error"] = "批量输出不足"
                job["done"] = len(files)
                job["failed"] = max(0, len(job["items"]) - len(files))
                sec = round(time.time() - t_item, 1)
                job["timings"]["items"] = {str(j): round(sec / max(1, len(files)), 1)
                                           for j in range(len(files))}
                job["timings"]["batch_seconds"] = sec
            except Exception as exc:  # noqa: BLE001
                canceled = job.get("cancel")
                for it in job["items"]:
                    it["status"] = "canceled" if canceled else "failed"
                    it["error"] = "已取消" if canceled else str(exc)[:300]
                job["done"] = 0
                job["failed"] = 0 if canceled else len(job["items"])
            _save_jobs()
            break
        seed = job["seed"] if job["seed_mode"] == "fixed" else random.randint(1, 2**31 - 1)
        item["seed_used"] = seed
        if job.get("route") == "faceswap" and not item.get("prompt"):
            item["prompt_final"] = _faceswap_prompt()
        item["status"] = "running"
        item["started_at"] = datetime.now().isoformat(timespec="seconds")
        _save_jobs()
        t_item = time.time()
        try:
            res = run_item(job, idx, item, seed, host, port, comfy_url, py,
                           fetch=not batch_outputs,
                           comfy_dir=comfy_dir, vnccs_lib=vnccs_lib)
            if batch_outputs:
                item["remote_out"] = str(res)
            else:
                item["status"] = "done"
                item["file"] = f"{job_id}/{Path(res).name}"
                job["done"] += 1
        except Exception as exc:  # noqa: BLE001
            if job.get("cancel"):
                item["status"] = "canceled"
                item["error"] = "已取消"
            else:
                item["status"] = "failed"
                item["error"] = str(exc)[:300]
                job["failed"] += 1
        item["finished_at"] = datetime.now().isoformat(timespec="seconds")
        item["gen_seconds"] = round(time.time() - t_item, 1)
        job["timings"]["items"][str(idx)] = item["gen_seconds"]
        _save_jobs()
    phase("generate", t_gen)

    if batch_outputs:
        t = time.time()
        try:
            fstats = _fetch_outputs_via_bucket(job, host, port)
            if isinstance(fstats, dict):
                job["timings"]["fetch_stats"] = fstats
        except Exception as exc:  # noqa: BLE001
            job["fetch_error"] = str(exc)[:200]
            # 回退：逐张走桶
            for idx, item in enumerate(job["items"]):
                remote = item.get("remote_out")
                if item.get("status") == "failed" or not remote:
                    continue
                local = OUT_DIR / job_id / f"{idx:02d}.png"
                try:
                    _fetch_via_bucket(host, port, remote, str(local), job_id)
                except Exception as exc2:  # noqa: BLE001
                    item["error"] = str(exc2)[:300]
        done = failed = 0
        for idx, item in enumerate(job["items"]):
            local = OUT_DIR / job_id / f"{idx:02d}.png"
            if item.get("status") not in ("failed", "canceled") and local.is_file() and local.stat().st_size > 1000:
                item["status"] = "done"
                item["file"] = f"{job_id}/{local.name}"
                item.pop("error", None)
                done += 1
            elif job.get("cancel") and item.get("status") != "failed":
                item["status"] = "canceled"
                item["error"] = "已取消"
            else:
                item["status"] = "failed"
                item["error"] = item.get("error") or "结果取回失败"
                failed += 1
        job["done"], job["failed"] = done, failed
        phase("fetch", t)

    if job["stop_after"] and job["failed"] == 0 and job["done"] == job["total"]:
        with JOBS_LOCK:
            has_more_queued = bool(_queued_generations(_generation_key(job)))
        if platform != "vast" or has_more_queued:
            # 非 Vast 或队列里还有其他待跑任务，不能关机
            job["stopped"] = False
        else:
            try:
                subprocess.run([VAST, "stop", "instance", job["instance"]],
                               capture_output=True, timeout=180)
                job["stopped"] = True
            except Exception:  # noqa: BLE001
                job["stopped"] = False
    if job.get("cancel"):
        job["status"] = "canceled"
        job["error"] = "已取消"
        for item in job["items"]:
            if item["status"] in ("pending", "running"):
                item["status"] = "canceled"
                item["error"] = "已取消"
    else:
        job["status"] = "done" if job["failed"] == 0 else "failed"
    if job["failed"] and not job.get("cancel"):
        first_err = next(
            (i.get("error") for i in job["items"]
             if i.get("status") == "failed" and i.get("error")), None
        )
        job["error"] = (first_err or f"{job['failed']}/{job['total']} 张失败")[:300]
    job["timings"]["total"] = round(time.time() - t0, 1)
    _log_timing(job)
    _save_jobs()


_OWNER_LABEL_CACHE: dict[int, str] = {}
_OWNER_LABEL_LOCK = threading.Lock()


def _owner_label(owner_id) -> str:
    """内部数字主键 -> 对外可读标识（uid + 邮箱）。

    /api/jobs 一次返回上千条，每条都查一次库会拖慢轮询。
    这里带进程级缓存：用户邮箱/uid 几乎不变，重启后重建即可。
    查不到就返回空串，绝不能因为这一条拖垮整个列表。
    """
    if owner_id is None:
        return ""
    try:
        oid = int(owner_id)
    except (TypeError, ValueError):
        return ""
    with _OWNER_LABEL_LOCK:
        hit = _OWNER_LABEL_CACHE.get(oid)
    if hit is not None:
        return hit
    label = ""
    try:
        row = USER_STORE.get_user(oid)
        if row:
            uid = row.get("uid") or ""
            email = row.get("email") or ""
            label = ("%s · %s" % (uid, email)) if uid else email
    except Exception:  # noqa: BLE001
        label = ""
    with _OWNER_LABEL_LOCK:
        _OWNER_LABEL_CACHE[oid] = label
    return label


# 当前请求的用户 id，拿不到就返 None。
# 不能直接写 g.get("user")：g 在无请求上下文时会抛 RuntimeError，
# 而 _public() 被测试和离线脚本直接调用（已经踩过，两个旧测试因此报错）。
def _current_user_id() -> int | None:
    try:
        user = g.get("user")
    except RuntimeError:
        return None
    return (user or {}).get("id")


def _public(job: dict) -> dict:
    # 全部用 .get：存量脏数据缺字段时，宁可显示空白也不能 500。
    # （实测过：一条缺 created 的任务会让所有人的历史页打不开）
    return {
        **_generation_position(job),
        "status": job.get("status", ""),
        # 队列透明度：前面还有几个人/多少张/大约多久。只给计数，不泄露内容
        "queue_ahead": _queue_ahead_for(job),
        "items_total": len(job.get("items") or []),
        "cancel_requested": bool(job.get("cancel")) and job["status"] == "running",
        "error": job.get("error"),
        "total": job.get("total") or 0,
        "done": job.get("done") or 0,
        "failed": job.get("failed") or 0,
        "stopped": job.get("stopped"),
        "platform": job.get("platform", "vast"),
        "instance": job.get("instance", ""),
        "mode": job.get("mode", ""),
        "route": job.get("route", ""),
        "params": job.get("params") or {},
        "meta": job.get("meta") or {},
        "created": job.get("created") or "",
        # 归属信息：管理员能看到所有人的任务，但必须分清是谁的。
        # 普通用户只会拿到自己的任务，这两个字段对他们没副作用。
        # 只给对外 uid 和邮箱，不给内部数字主键。
        "owner_id": job.get("owner_id"),
        "owner": _owner_label(job.get("owner_id")),
        # 前端用它决定要不要把这张标成“他人作品”
        # （普通用户只会拿到自己的，恒为 true）
        "is_mine": job.get("owner_id") == _current_user_id(),
        "timings": job.get("timings"),
        "eta": _eta_estimate(job),
        "inputs_error": job.get("inputs_error"),
        "fetch_error": job.get("fetch_error"),
        "items": [
            {"idx": i, "status": it.get("status", ""), "file": it.get("file"), "error": it.get("error"),
             "started_at": it.get("started_at"), "finished_at": it.get("finished_at"),
             "gen_seconds": it.get("gen_seconds"), "seed": it.get("seed_used"),
             "prompt_user": it.get("prompt"), "prompt_final": it.get("prompt_final"),
             "negative": it.get("negative") if job.get("route") in ("compose_none", "compose_identity", "compose_both", "compose_reference") else None}
            for i, it in enumerate(job.get("items") or [])
        ],
    }


# ---------- 环境配置（云拷贝大件 + 开机补小件 + 自动停机） ----------

HF_CONN = "47289"
ENV_JOBS: dict[str, dict] = {}
ENV_PROCS: dict[str, subprocess.Popen] = {}
ENV_LOCK = threading.Lock()


def _run_env(job_id: str) -> None:
    with ENV_LOCK:
        job = ENV_JOBS[job_id]
        job["status"] = "running"

        def log(line: str) -> None:
            job["log"].append(line.rstrip())
            if len(job["log"]) > 400:
                del job["log"][:-400]
            _save_env(job)

        try:
            # 阶段 0：确保停机（云拷贝不需要 GPU）
            # 说明：远端 HF 云拷贝依赖 ListObjects，HF 网关未实现（501），不可用，
            # 只能在实例内直连 HF 下载，因此必须开机。
            job["phase"] = "开机安装"
            try:
                log(f"== 实例当前状态：{instance_info(job['instance'])['status']} ==")
            except Exception:  # noqa: BLE001
                pass
            log("== 开机安装（模型直连 HF 下载，装完自动停机）==")
            proc = subprocess.Popen(
                ["bash", str(APP_DIR / "boot_instance.sh"), job["instance"], "install", "--auto-stop"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
            )
            ENV_PROCS[job["id"]] = proc
            for line in proc.stdout:
                if ("Welcome to vast.ai" in line or line.lstrip().startswith("Have fun!")
                        or line.lstrip().startswith("AI agents:")):
                    continue
                log(line)
            rc = proc.wait()
            if job.get("status") == "stopped":
                job["phase"] = "已停止"
                return
            job["status"] = "done" if rc == 0 else "failed"
            if rc != 0:
                job["error"] = "开机安装阶段失败"
            job["phase"] = "完成" if rc == 0 else job["phase"]
        except Exception as exc:  # noqa: BLE001
            job["status"] = "failed"
            job["error"] = str(exc)[:300]
        finally:
            ENV_PROCS.pop(job["id"], None)
            _save_env(job)


ENV_FILE = APP_DIR / "data" / "env_jobs.json"


def _save_env(job: dict) -> None:
    try:
        tmp = ENV_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(ENV_JOBS, ensure_ascii=False), encoding="utf-8")
        tmp.replace(ENV_FILE)
    except Exception:  # noqa: BLE001
        pass


def _load_env() -> None:
    try:
        data = json.loads(ENV_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for j in data.values():
                if j.get("status") in ("queued", "running"):
                    j["status"] = "interrupted"
                    j["phase"] = "已中断"
                    j["error"] = "服务重启，任务中断"
            ENV_JOBS.update(data)
    except Exception:  # noqa: BLE001
        pass


_load_env()


# ---------- HTTP ----------

@app.get("/api/health")
def health():
    return jsonify({"ok": True})


@app.get("/api/instance/<instance_id>")
def api_instance(instance_id: str):
    try:
        return jsonify(instance_info(instance_id))
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)[:200]}), 404


@app.get("/api/autodl")
def api_autodl():
    return jsonify(autodl_config())


@app.post("/api/autodl")
def api_autodl_save():
    data = request.get_json(silent=True) or {}
    host = str(data.get("host") or "").strip()
    try:
        port = int(data.get("port") or 0)
    except (TypeError, ValueError):
        return jsonify({"error": "端口需要数字"}), 400
    if not host or not (0 < port < 65536):
        return jsonify({"error": "需要主机和端口"}), 400
    autodl_save(host, port)
    return jsonify({"ok": True, **autodl_config()})


@app.get("/api/autodl/status")
def api_autodl_status():
    cfg = autodl_config()
    cmd = ("curl -s -m 3 -o /dev/null -w '%{http_code}' "
           "http://127.0.0.1:8188/system_stats; echo; hostname")
    try:
        rc, out, err = _ssh(cfg["host"], cfg["port"], cmd, timeout=45)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"ssh": False, "comfy": False, "token": AUTODL_TOKEN.is_file(),
                        "host": cfg["host"], "port": cfg["port"],
                        "error": str(exc)[:150]})
    lines = [x.strip() for x in out.splitlines() if x.strip()]
    code = lines[-2] if len(lines) >= 2 else (lines[-1] if lines else "")
    return jsonify({"ssh": rc == 0, "comfy": code == "200", "token": AUTODL_TOKEN.is_file(),
                    "host": cfg["host"], "port": cfg["port"],
                    "error": "" if rc == 0 else (err or out).strip()[:150]})


_GPU_STATUS_LOCK = threading.Lock()
_GPU_STATUS_CACHE: dict = {"at": 0.0, "payload": None}
GPU_STATUS_TTL = 15.0


def _gpu_status_probe() -> dict:
    """真去问一次后端机器：SSH 通不通、ComfyUI 起没起。

    只回状态，不回 host/port —— 这个接口是给页面上的状态灯用的，
    没必要把后端地址摊给每个浏览器。
    """
    cfg = autodl_config()
    cmd = ("curl -s -m 3 -o /dev/null -w '%{http_code}' "
           "http://127.0.0.1:8188/system_stats; echo")
    try:
        rc, out, err = _ssh(cfg["host"], cfg["port"], cmd, timeout=20)
    except Exception as exc:  # noqa: BLE001
        return {"state": "down", "label": "GPU 离线", "ssh": False, "comfy": False,
                "detail": str(exc)[:160]}
    lines = [x.strip() for x in out.splitlines() if x.strip()]
    code = lines[-1] if lines else ""
    ssh_ok = rc == 0
    comfy_ok = ssh_ok and code == "200"
    if comfy_ok:
        return {"state": "ready", "label": "GPU 就绪", "ssh": True, "comfy": True,
                "detail": "SSH 正常，ComfyUI 已就绪"}
    if ssh_ok:
        return {"state": "ssh", "label": "ComfyUI 未启动", "ssh": True, "comfy": False,
                "detail": "SSH 正常，但 ComfyUI 没有响应（端口 8188 未返回 200）"}
    return {"state": "down", "label": "GPU 离线", "ssh": False, "comfy": False,
            "detail": (err or out).strip()[:160] or "SSH 连不上后端机器"}


@app.get("/api/gpu/status")
def api_gpu_status():
    """顶部状态灯的灯色来源。

    缓存 15 秒，因为每个打开页面的浏览器都在轮询，没缓存就会不停 SSH 到 GPU 机器。
    检查期间抢不到锁就回上一次的结果 —— 宁可给个旧值，也不要让请求排队卡住。
    force=1 供「点一下立刻重测」用，会绕过缓存但仍然串行。
    """
    force = request.args.get("force") in ("1", "true", "yes")
    cache = _GPU_STATUS_CACHE
    payload = cache["payload"]
    fresh = payload is not None and (time.time() - cache["at"]) < GPU_STATUS_TTL
    if fresh and not force:
        return jsonify({**payload, "age": round(time.time() - cache["at"], 1), "cached": True})
    if not _GPU_STATUS_LOCK.acquire(blocking=False):
        if payload is not None:
            return jsonify({**payload, "age": round(time.time() - cache["at"], 1), "cached": True})
        return jsonify({"state": "checking", "label": "检测中", "ssh": False, "comfy": False,
                        "detail": "正在检测后端机器", "age": 0.0, "cached": False})
    try:
        result = _gpu_status_probe()
        cache["payload"] = result
        cache["at"] = time.time()
        return jsonify({**result, "age": 0.0, "cached": False})
    finally:
        _GPU_STATUS_LOCK.release()


@app.get("/api/vast/status")
def api_vast_status():
    iid = (request.args.get("instance_id") or "").strip()
    if not iid:
        return jsonify({"error": "缺少实例 ID"}), 400
    try:
        info = instance_info(iid)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"ssh": False, "comfy": False, "status": "unknown",
                        "error": str(exc)[:150]})
    status = info.get("status") or "unknown"
    base = {"status": status, "gpu": info.get("gpu") or "", "dph": info.get("dph") or 0}
    if status != "running":
        return jsonify({**base, "ssh": False, "comfy": False, "error": "实例未运行"})
    cmd = ("code=$(curl -s -m 3 -o /dev/null -w '%{http_code}' "
           "http://127.0.0.1:18188/system_stats); "
           "[ \"$code\" = 200 ] || code=$(curl -s -m 3 -o /dev/null -w '%{http_code}' "
           "http://127.0.0.1:8188/system_stats); echo \"$code\"; hostname")
    try:
        host, port = ssh_target(iid)
        rc, out, err = _ssh(host, port, cmd, timeout=60)
    except Exception as exc:  # noqa: BLE001
        return jsonify({**base, "ssh": False, "comfy": False, "error": str(exc)[:150]})
    lines = [x.strip() for x in out.splitlines() if x.strip()]
    code = lines[-2] if len(lines) >= 2 else (lines[-1] if lines else "")
    return jsonify({**base, "ssh": rc == 0, "comfy": code == "200",
                    "error": "" if rc == 0 else (err or out).strip()[:150]})


_POSE_META_CACHE: dict = {"mtime": 0.0, "map": {}}
_VIEW_BY_SUFFIX = {"front": "正面", "side": "侧面", "diag": "斜侧", "high": "俯视", "low": "仰视"}


def _pose_meta() -> dict:
    try:
        mtime = POSE_META_FILE.stat().st_mtime
    except OSError:
        return {}
    if _POSE_META_CACHE["mtime"] == mtime:
        return _POSE_META_CACHE["map"]
    try:
        data = json.loads(POSE_META_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    meta = {}
    for it in (data if isinstance(data, list) else []):
        pid = str(it.get("id") or "")
        if pid:
            meta[pid] = it
    _POSE_META_CACHE["mtime"] = mtime
    _POSE_META_CACHE["map"] = meta
    return meta


def _pose_ref_group(stem: str, details: dict) -> tuple[str, str]:
    code_match = re.search(r"_(P\d+)", stem)
    code = code_match.group(1) if code_match else stem
    return details.get("体系") or stem.split("_P")[0], details.get("姿势编号") or code


def _read_pose_people() -> dict:
    try:
        annotations = json.loads(POSE_PEOPLE_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(annotations, dict):
        raise ValueError("invalid pose annotations")
    return annotations


_COSTUME_ADULT_RE = re.compile(
    r"无内衣|裸|透视|蕾丝|无下装|无内裤|裸露|丁字裤|吊带袜|渔网|半罩杯|无肩带|"
    r"性感|诱惑|纯欲|超短|热裤|迷你|睡裙|睡衣|抹胸|吊带|内衣|内裤|bralette|"
    r"连体衣|敞开|半透|短款上衣|旗袍|眼罩|项圈|长手套", re.I)


def _costume_text_adult(*parts) -> bool:
    return bool(_COSTUME_ADULT_RE.search(" ".join(str(p or "") for p in parts)))


def _ref_item_visible(it: dict) -> bool:
    return material_visible(g.user, {
        "owner_id": it.get("owner_id"),
        "visibility": it.get("visibility", "public"),
    })


def _ref_item_editable(it: dict) -> bool:
    return bool(g.user.get("role") == "admin" or (
        it.get("visibility", "public") != "public"
        and it.get("owner_id") is not None and it.get("owner_id") == g.user.get("id")))


def _ref_access_fields(it: dict) -> dict:
    public = it.get("owner_id") is None or it.get("visibility", "public") == "public"
    return {"library_scope": "public" if public else "personal",
            "can_edit": _ref_item_editable(it),
            "is_mine": it.get("owner_id") == g.user.get("id")}


@app.get("/api/ref_poses")
def api_ref_poses():
    if not _adult_access():
        return jsonify({"poses": [], "categories": []})
    meta = _pose_meta()
    try:
        annotations = _read_pose_people()
    except (OSError, ValueError):
        annotations = {}
    rows = []
    if REF_POSE_DIR.is_dir():
        for p in sorted(REF_POSE_DIR.glob("*.png")):
            if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.png", p.name):
                continue
            stem = p.stem
            it = meta.get(stem, {})
            if not _ref_item_visible(it):
                continue
            suffix = stem.rsplit("_", 1)[-1]
            family, code = _pose_ref_group(stem, it)
            guidance = annotations.get(f"details:{p.name}", {})
            rows.append({
                "name": p.name,
                "stem": stem,
                "label": guidance.get("label") or it.get("姿势名称") or stem,
                "family": family,
                "category": it.get("分类") or "未分类",
                "view": it.get("角度") or _VIEW_BY_SUFFIX.get(suffix, "未标注"),
                "code": code,
                "personal": not it.get("系统姿势") and bool(re.match(r"^user[-_]", stem)),
                "people": annotations.get(f"{family}|{code}", ""),
                "pose_prompt": guidance.get("pose_prompt", ""),
                "scene_prompt": guidance.get("scene_prompt", ""),
                "outfit_prompt": guidance.get("outfit_prompt", ""),
                **_ref_access_fields(it),
            })
    cats = sorted({r["category"] for r in rows if r["category"]})
    return jsonify({"poses": rows, "categories": cats})


@app.post("/api/ref_pose_people")
def api_ref_pose_people():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "缺少姿势标注"}), 400
    name, people = data.get("name"), data.get("people")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.\-]+\.png", name):
        return jsonify({"error": "姿势名称不合法"}), 400
    if people not in ("", "single", "double"):
        return jsonify({"error": "请选择单人、双人或未标注"}), 400
    path = REF_POSE_DIR / name
    if not path.is_file():
        return jsonify({"error": "姿势不存在"}), 404
    if not _adult_access():
        return jsonify({"error": "需要开通「无审查」权限"}), 403
    if not _ref_item_editable(_pose_meta().get(path.stem, {})):
        return jsonify({"error": "无权修改该姿势"}), 403
    family, code = _pose_ref_group(path.stem, _pose_meta().get(path.stem, {}))
    key = f"{family}|{code}"
    guidance = {}
    if "label" in data:
        label = data["label"]
        if not isinstance(label, str) or len(label) > 100:
            return jsonify({"error": "名称最多 100 字"}), 400
        guidance["label"] = label.strip()
    for field in ("pose_prompt", "scene_prompt", "outfit_prompt"):
        if field not in data:
            continue
        value = data[field]
        if not isinstance(value, str) or len(value) > 500:
            return jsonify({"error": "每项提示词最多 500 字"}), 400
        guidance[field] = value.strip()
    try:
        with POSE_PEOPLE_LOCK:
            annotations = _read_pose_people()
            if people:
                annotations[key] = people
            else:
                annotations.pop(key, None)
            if guidance:
                details_key = f"details:{name}"
                details = {**annotations.get(details_key, {}), **guidance}
                if any(details.values()):
                    annotations[details_key] = details
                else:
                    annotations.pop(details_key, None)
            POSE_PEOPLE_FILE.parent.mkdir(parents=True, exist_ok=True)
            pending = POSE_PEOPLE_FILE.with_suffix(".json.tmp")
            pending.write_text(json.dumps(annotations, ensure_ascii=False, indent=2), encoding="utf-8")
            pending.replace(POSE_PEOPLE_FILE)
    except (OSError, ValueError):
        return jsonify({"error": "姿势标注保存失败"}), 500
    return jsonify({"people": people, **guidance})


@app.get("/api/ref_pose_img/<name>")
def api_ref_pose_img(name: str):
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.(png|webp)", name):
        abort(400)
    if not (REF_POSE_DIR / name).is_file():
        abort(404)
    mime = "image/webp" if name.lower().endswith(".webp") else "image/png"
    return send_from_directory(REF_POSE_DIR, name, mimetype=mime)


@app.get("/api/ref_pose_thumb/<name>")
def api_ref_pose_thumb(name: str):
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.(png|webp)", name):
        abort(400)
    if not _adult_access():
        abort(404)
    if not _ref_item_visible(_pose_meta().get(Path(name).stem, {})):
        abort(404)
    thumb = REF_POSE_THUMB_DIR / f"{Path(name).stem}.webp"
    if thumb.is_file():
        return send_from_directory(REF_POSE_THUMB_DIR, thumb.name, mimetype="image/webp")
    if (REF_POSE_DIR / name).is_file():
        mime = "image/webp" if name.lower().endswith(".webp") else "image/png"
        return send_from_directory(REF_POSE_DIR, name, mimetype=mime)
    abort(404)


_PORTRAIT_META_CACHE: dict = {"mtime": 0.0, "map": {}}


def _update_pose_meta(stem: str, updates: dict) -> None:
    raw = []
    if POSE_META_FILE.is_file():
        try:
            data = json.loads(POSE_META_FILE.read_text(encoding="utf-8"))
            raw = data if isinstance(data, list) else []
        except Exception:  # noqa: BLE001
            raw = []
    for it in raw:
        if isinstance(it, dict) and str(it.get("id") or "") == stem:
            it.update(updates)
            break
    else:
        raw.append({"id": stem, **updates})
    POSE_META_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = POSE_META_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(raw, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(POSE_META_FILE)
    _POSE_META_CACHE["mtime"] = 0.0


def _portrait_meta() -> dict:
    try:
        mtime = PORTRAIT_META_FILE.stat().st_mtime
    except OSError:
        return {}
    if _PORTRAIT_META_CACHE["mtime"] == mtime:
        return _PORTRAIT_META_CACHE["map"]
    try:
        data = json.loads(PORTRAIT_META_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    meta = {}
    for it in (data if isinstance(data, list) else []):
        pid = str(it.get("id") or "")
        if pid:
            meta[pid] = it
    _PORTRAIT_META_CACHE["mtime"] = mtime
    _PORTRAIT_META_CACHE["map"] = meta
    return meta


def _update_portrait_meta(stem: str, updates: dict) -> None:
    raw = []
    if PORTRAIT_META_FILE.is_file():
        try:
            data = json.loads(PORTRAIT_META_FILE.read_text(encoding="utf-8"))
            raw = data if isinstance(data, list) else []
        except Exception:  # noqa: BLE001
            raw = []
    for it in raw:
        if isinstance(it, dict) and str(it.get("id") or "") == stem:
            it.update(updates)
            break
    else:
        raw.append({"id": stem, **updates})
    PORTRAIT_META_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = PORTRAIT_META_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(raw, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(PORTRAIT_META_FILE)


@app.get("/api/ref_portraits")
def api_ref_portraits():
    meta = _portrait_meta()
    rows = []
    if REF_PORTRAIT_DIR.is_dir():
        for p in sorted(REF_PORTRAIT_DIR.glob("*.webp")):
            if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.webp", p.name):
                continue
            stem = p.stem
            it = meta.get(stem, {})
            if not _ref_item_visible(it):
                continue
            rows.append({
                "name": p.name,
                "id": stem,
                "label": it.get("标题") or it.get("发型名称") or stem,
                "category": it.get("分区") or "个人补充",
                "hair": it.get("发长") or "未标注",
                "hairstyle": it.get("发型名称") or "",
                "hot": bool(it.get("热门")),
                **_ref_access_fields(it),
            })
    rows.sort(key=lambda r: (not r["hot"], r["label"]))
    cats = sorted({r["category"] for r in rows})
    hairs = sorted({r["hair"] for r in rows})
    styles = sorted({r["hairstyle"] for r in rows if r["hairstyle"]})
    return jsonify({"portraits": rows, "categories": cats,
                    "hairs": hairs, "hairstyles": styles})


@app.post("/api/ref_portrait_meta")
def api_ref_portrait_meta():
    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or "")
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.webp", name):
        return jsonify({"error": "头像名不合法"}), 400
    if not (REF_PORTRAIT_DIR / name).is_file():
        return jsonify({"error": "头像不存在"}), 404
    stem = Path(name).stem
    if not _ref_item_editable(_portrait_meta().get(stem, {})):
        return jsonify({"error": "无权修改该头像"}), 403
    updates: dict = {}
    for src, dst, limit in (("label", "标题", 100), ("category", "分区", 40),
                            ("hair", "发长", 40), ("hairstyle", "发型名称", 100)):
        if src in data:
            updates[dst] = str(data.get(src) or "").strip()[:limit]
    if not updates:
        return jsonify({"error": "没有可保存的字段"}), 400
    if "分区" in updates and not updates["分区"]:
        updates["分区"] = "个人补充"
    if "发长" in updates and not updates["发长"]:
        updates["发长"] = "未标注"
    _update_portrait_meta(stem, updates)
    it = _portrait_meta().get(stem, {})
    row = {
        "name": name,
        "id": stem,
        "label": it.get("标题") or it.get("发型名称") or stem,
        "category": it.get("分区") or "个人补充",
        "hair": it.get("发长") or "未标注",
        "hairstyle": it.get("发型名称") or "",
        "hot": bool(it.get("热门")),
    }
    return jsonify({"ok": True, "portrait": row})


@app.get("/api/ref_portrait_img/<name>")
def api_ref_portrait_img(name: str):
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.webp", name):
        abort(400)
    if not (REF_PORTRAIT_DIR / name).is_file():
        abort(404)
    if not _ref_item_visible(_portrait_meta().get(Path(name).stem, {})):
        abort(404)
    return send_from_directory(REF_PORTRAIT_DIR, name, mimetype="image/webp")


@app.get("/api/ref_portrait_thumb/<name>")
def api_ref_portrait_thumb(name: str):
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.webp", name):
        abort(400)
    if not (REF_PORTRAIT_DIR / name).is_file():
        abort(404)
    if not _ref_item_visible(_portrait_meta().get(Path(name).stem, {})):
        abort(404)
    return send_from_directory(REF_PORTRAIT_DIR, name, mimetype="image/webp")


def _read_prompt_meta() -> dict:
    try:
        meta = json.loads(PROMPT_META_FILE.read_text(encoding="utf-8"))
        return meta if isinstance(meta, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _write_prompt_meta(meta: dict) -> None:
    PROMPT_META_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = PROMPT_META_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(PROMPT_META_FILE)


PROMPT_GENERATION_PRESETS = ("", "keep", "fast", "enhanced")

# 提示词审核状态：
#   draft    用户新建，仅本人与管理员可见
#   pending  本人已申请公开，等管理员审
#   approved 审核通过，其他人可见
#   rejected 被驳回，仅本人与管理员可见（review_note 写理由）
PROMPT_STATUSES = ("draft", "pending", "approved", "rejected")
PROMPT_REVIEWABLE = ("draft", "rejected")   # 这两种状态可以申请公开


def split_legacy_prompt(text: str) -> tuple[str, str]:
    label = r"(?:negative(?:[ \t]+prompts?)?|(?:负向|反向|负面)提示词)"
    marker = re.search(
        rf"(^|\s)(?:\#{{1,6}}[ \t]+)?(?:(?:\*\*|__)?\[{label}\][ \t]*[:：]?"
        rf"|(?:\*\*|__)?{label}(?:\*\*|__)?[ \t]*[:：])(?:\*\*|__)?",
        text, re.IGNORECASE,
    )
    if not marker:
        return text, ""
    return text[:marker.start()].rstrip(), text[marker.end():].strip()


def _prompt_preset_fields(meta: dict, title: str, category: str) -> dict:
    preset = meta.get("generation_preset", "")
    if preset not in PROMPT_GENERATION_PRESETS:
        preset = ""
    category_default = "enhanced" if category == "自由组合" and title.strip() != "组合" else "keep"
    return {"generation_preset": preset, "effective_generation_preset": preset or category_default}


_SAFE_PROMPT_RE = re.compile(r"动漫转真人|高清化|高清修复|超分|画质提升|放大")


def _prompt_is_adult(m: dict, title: str = "", category: str = "") -> bool:
    """是否成人内容。

    优先用管理员手动标记（meta.nsfw 为 bool）。只有“没标过”时才回退到关键词
    猜测 —— 关键词法只能识别少数安全类型，一旦新条目不属于那几个词就会被
    归为成人，导致普通用户几乎看不到内容（实测 20 条里 18 条被这种误判挡掉）。
    """
    if isinstance(m.get("nsfw"), bool):
        return m["nsfw"]
    return not _SAFE_PROMPT_RE.search(f"{title} {category}")


def _prompt_nsfw_source(m: dict) -> str:
    """标记来源：manual=管理员认为设过；guess=靠关键词猜。"""
    return "manual" if isinstance(m.get("nsfw"), bool) else "guess"


def _prompt_status(m: dict) -> str:
    """推断条目状态。

    老数据没有 status 字段：owner_id 为空且 visibility=public 的是管理员建的公共
    条目，直接视为 approved，不能因为升级把现有 20 条提示词全部“下架”。
    """
    status = m.get("status")
    if status in PROMPT_STATUSES:
        return status
    if m.get("owner_id") is None and m.get("visibility", "public") == "public":
        return "approved"
    return "draft"


def _prompt_entry_visible(m: dict) -> bool:
    if g.user.get("role") == "admin":
        return True
    owner = m.get("owner_id")
    mine = owner is not None and owner == g.user.get("id")
    status = _prompt_status(m)
    if mine:
        return True                      # 自己的草稿/待审/驳回都能看
    if status != "approved":
        return False                     # 未过审的别人一律看不到
    return material_visible(g.user, {
        "owner_id": owner,
        "visibility": m.get("visibility", "public"),
    })


def _require_admin():
    if g.user.get("role") != "admin":
        return jsonify({"error": "需要管理员权限"}), 403
    return None


def _prompt_review_fields(m: dict) -> dict:
    status = _prompt_status(m)
    owner = m.get("owner_id")
    mine = owner is not None and owner == g.user.get("id")
    is_admin = g.user.get("role") == "admin"
    return {
        "status": status,
        "owner_id": owner,
        "is_mine": mine,
        "can_edit": _prompt_entry_editable(m),
        "library_scope": "public" if status == "approved" and m.get("visibility", "public") == "public" else "personal",
        "can_submit": bool(mine and status in PROMPT_REVIEWABLE),
        "review_note": m.get("review_note") or "",
        "submitted_at": m.get("submitted_at") or "",
        # 成人标记：null 表示管理员尚未设定（前端显示为“未标记”）
        "nsfw": m.get("nsfw") if isinstance(m.get("nsfw"), bool) else None,
        "nsfw_source": _prompt_nsfw_source(m),
        "can_set_nsfw": bool(is_admin),
    }


def _prompt_entry_editable(m: dict) -> bool:
    return bool(g.user.get("role") == "admin" or (
        not (_prompt_status(m) == "approved" and m.get("visibility", "public") == "public")
        and m.get("owner_id") is not None and m.get("owner_id") == g.user.get("id")))


def _adult_ok_for(meta: dict, title: str = "", category: str = "") -> bool:
    """当前用户能否看这条成人程度的内容。

    管理员必须能看到全部：他们要逐条标“是否成人”，如果被无审查门禁挡住，
    就根本看不到待标记的条目。
    """
    if g.user.get("role") == "admin":
        return True
    return _adult_access() or not _prompt_is_adult(meta, title, category)


@app.get("/api/prompts")
def api_prompts():
    meta = _read_prompt_meta()
    rows = []
    if PROMPT_DIR.is_dir():
        for p in sorted(PROMPT_DIR.glob("*.txt")):
            if re.fullmatch(r"[A-Za-z0-9_.\-]+\.txt", p.name):
                m = meta.get(p.name, {}) if isinstance(meta, dict) else {}
                if not _prompt_entry_visible(m):
                    continue
                try:
                    raw = p.read_text(encoding="utf-8")
                except OSError:
                    raw = ""
                if "negative" not in m:
                    raw, _ = split_legacy_prompt(raw)
                preview = re.sub(r"\s+", " ", raw).strip()[:180]
                ex = PROMPT_EXAMPLE_DIR / f"{p.stem}.webp"
                title = m.get("title") or p.stem.replace("_", " ")
                category = m.get("category") or "其他"
                if not _adult_ok_for(m, title, category):
                    continue
                rows.append({
                    "name": p.name,
                    "title": title,
                    "category": category,
                    **_prompt_preset_fields(m, title, category),
                    "description": m.get("description") or "",
                    "preview": preview,
                    **_prompt_review_fields(m),
                    "example": (f"api/prompts/example/{p.stem}.webp?v={int(ex.stat().st_mtime)}"
                                if ex.is_file() else ""),
                })
    cats = sorted({r["category"] for r in rows})
    return jsonify({"prompts": rows, "categories": cats})


@app.post("/api/prompts")
def api_prompt_save():
    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or "").strip()
    title = str(data.get("title") or "").strip()
    category = str(data.get("category") or "").strip() or "其他"
    description = str(data.get("description") or "").strip()[:300]
    preset = data.get("generation_preset")
    if "generation_preset" in data and preset not in PROMPT_GENERATION_PRESETS:
        return jsonify({"error": "无效的默认生成模式"}), 400
    text = data.get("text")
    if text is None:
        return jsonify({"error": "缺少提示词内容"}), 400
    text = str(text)
    negative = data.get("negative")
    if negative is not None and not isinstance(negative, str):
        return jsonify({"error": "负向提示词必须是文本"}), 400
    if not title:
        return jsonify({"error": "请填写标题"}), 400
    if not name:
        name = "prompt_" + time.strftime("%Y%m%d_%H%M%S") + ".txt"
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.txt", name):
        return jsonify({"error": "文件名只能用字母、数字、下划线、点和横线，并以 .txt 结尾"}), 400
    PROMPT_DIR.mkdir(parents=True, exist_ok=True)
    p = PROMPT_DIR / name
    with PROMPT_META_LOCK:
        if data.get("create_only") and p.exists():
            return jsonify({"error": "同名提示词已存在，请换个文件名"}), 409
        meta = _read_prompt_meta()
        old_entry = meta.get(name, {})
        if (p.exists() or old_entry) and not _prompt_entry_editable(old_entry):
            return jsonify({"error": "无权修改该提示词"}), 403
        entry = {**old_entry, "title": title, "category": category, "description": description}
        if not old_entry:
            entry["owner_id"] = g.user["id"]
            entry["visibility"] = "private"
            entry["status"] = "draft"
        elif (g.user.get("role") != "admin" and _prompt_status(old_entry) == "approved"
              and old_entry.get("owner_id") is not None):
            # 本人改已过审的公共条目 → 退回待审，否则等于绕过了审核
            entry["status"] = "pending"
            entry["submitted_at"] = datetime.now().isoformat(timespec="seconds")
            entry["review_note"] = ""
        if negative is None:
            text, legacy_negative = split_legacy_prompt(text)
            negative = legacy_negative or entry.get("negative", "")
        entry["negative"] = negative
        if preset is not None:
            entry["generation_preset"] = preset
        # 成人标记只能管理员设：允许作者自己设的话，可以把露骨内容标成“非成人”
        # 绕过无审查门禁，而审核员未必逐条看提示词。
        if "nsfw" in data and g.user.get("role") == "admin":
            raw = data.get("nsfw")
            if raw is None or raw == "":
                entry.pop("nsfw", None)          # 清回“未标记”
            else:
                entry["nsfw"] = bool(raw)
            entry["nsfw_marked_by"] = g.user.get("id")
            entry["nsfw_marked_at"] = datetime.now().isoformat(timespec="seconds")
        p.write_text(text, encoding="utf-8")
        meta[name] = entry
        _write_prompt_meta(meta)
    return jsonify({"ok": True, "name": name, "title": title, "category": category,
                    "description": description, "text": text, "negative": negative,
                    **_prompt_preset_fields(entry, title, category),
                    **_prompt_review_fields(entry)})


@app.get("/api/prompts/<name>")
def api_prompt(name: str):
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.txt", name):
        return jsonify({"error": "提示词名不合法"}), 400
    p = PROMPT_DIR / name
    with PROMPT_META_LOCK:
        if not p.is_file():
            return jsonify({"error": "提示词不存在"}), 404
        meta = _read_prompt_meta().get(name, {})
        if not _prompt_entry_visible(meta):
            return jsonify({"error": "提示词不存在"}), 404
        if not _adult_ok_for(meta, meta.get("title", ""), meta.get("category", "")):
            return jsonify({"error": "提示词不存在"}), 404
        text = p.read_text(encoding="utf-8")
    if "negative" in meta:
        negative = meta["negative"]
    else:
        text, negative = split_legacy_prompt(text)
    title = meta.get("title") or p.stem.replace("_", " ")
    category = meta.get("category") or "其他"
    return jsonify({"name": name, "text": text, "negative": negative,
                    **_prompt_preset_fields(meta, title, category),
                    **_prompt_review_fields(meta)})


@app.post("/api/prompts/submit")
def api_prompt_submit():
    """本人把草稿/驳回的提示词提交审核。"""
    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.txt", name):
        return jsonify({"error": "提示词名不合法"}), 400
    if not (PROMPT_DIR / name).is_file():
        return jsonify({"error": "提示词不存在"}), 404
    with PROMPT_META_LOCK:
        meta = _read_prompt_meta()
        entry = meta.get(name, {})
        if entry.get("owner_id") is None or entry.get("owner_id") != g.user.get("id"):
            if g.user.get("role") != "admin":
                return jsonify({"error": "只能提交自己的提示词"}), 403
        status = _prompt_status(entry)
        if status not in PROMPT_REVIEWABLE:
            return jsonify({"error": f"当前状态（{status}）不能提交审核"}), 409
        entry["status"] = "pending"
        entry["submitted_at"] = datetime.now().isoformat(timespec="seconds")
        entry["review_note"] = ""
        meta[name] = entry
        _write_prompt_meta(meta)
    return jsonify({"ok": True, "name": name, "status": "pending"})


@app.post("/api/prompts/withdraw")
def api_prompt_withdraw():
    """本人撤回待审的申请，退回草稿。"""
    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.txt", name):
        return jsonify({"error": "提示词名不合法"}), 400
    with PROMPT_META_LOCK:
        meta = _read_prompt_meta()
        entry = meta.get(name, {})
        if not entry:
            return jsonify({"error": "提示词不存在"}), 404
        if entry.get("owner_id") != g.user.get("id") and g.user.get("role") != "admin":
            return jsonify({"error": "只能撤回自己的申请"}), 403
        if _prompt_status(entry) != "pending":
            return jsonify({"error": "只有待审核状态才能撤回"}), 409
        entry["status"] = "draft"
        meta[name] = entry
        _write_prompt_meta(meta)
    return jsonify({"ok": True, "name": name, "status": "draft"})


@app.get("/api/prompt-review/pending")
def api_prompt_review_pending():
    """管理员：待审核列表。"""
    denied = _require_admin()
    if denied:
        return denied
    meta = _read_prompt_meta()
    rows = []
    for name, m in meta.items():
        if not isinstance(m, dict) or _prompt_status(m) != "pending":
            continue
        if not (PROMPT_DIR / name).is_file():
            continue
        owner = m.get("owner_id")
        owner_label = ""
        if owner is not None:
            try:
                info = USER_STORE.get_user(int(owner)) or {}
                owner_label = info.get("name") or info.get("email") or f"#{owner}"
            except Exception:  # noqa: BLE001
                owner_label = f"#{owner}"
        try:
            raw = (PROMPT_DIR / name).read_text(encoding="utf-8")
        except OSError:
            raw = ""
        rows.append({
            "name": name,
            "title": m.get("title") or Path(name).stem,
            "category": m.get("category") or "其他",
            "description": m.get("description") or "",
            "preview": re.sub(r"\s+", " ", raw).strip()[:180],
            "owner": owner_label,
            "submitted_at": m.get("submitted_at") or "",
            "review_note": m.get("review_note") or "",
        })
    rows.sort(key=lambda r: r.get("submitted_at") or "")
    return jsonify({"pending": rows, "count": len(rows)})


@app.post("/api/prompt-review/decide")
def api_prompt_review_decide():
    """管理员：通过或驳回。通过后 visibility 置 public。"""
    denied = _require_admin()
    if denied:
        return denied
    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or "").strip()
    action = str(data.get("action") or "").strip()
    note = str(data.get("note") or "").strip()[:300]
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.txt", name):
        return jsonify({"error": "提示词名不合法"}), 400
    if action not in ("approve", "reject"):
        return jsonify({"error": "未知操作"}), 400
    with PROMPT_META_LOCK:
        meta = _read_prompt_meta()
        entry = meta.get(name, {})
        if not entry:
            return jsonify({"error": "提示词不存在"}), 404
        if action == "approve":
            entry["status"] = "approved"
            entry["visibility"] = "public"
            entry["review_note"] = ""
            entry["reviewed_at"] = datetime.now().isoformat(timespec="seconds")
            entry["reviewed_by"] = g.user.get("id")
        else:
            entry["status"] = "rejected"
            entry["visibility"] = "private"
            entry["review_note"] = note
            entry["reviewed_at"] = datetime.now().isoformat(timespec="seconds")
            entry["reviewed_by"] = g.user.get("id")
        meta[name] = entry
        _write_prompt_meta(meta)
    return jsonify({"ok": True, "name": name, "status": entry["status"]})


@app.get("/api/prompts/example/<name>")
def api_prompt_example(name: str):
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.webp", name):
        abort(400)
    if not (PROMPT_EXAMPLE_DIR / name).is_file():
        abort(404)
    stem = Path(name).stem
    with PROMPT_META_LOCK:
        meta = _read_prompt_meta().get(stem + ".txt", {})
    if not _prompt_entry_visible(meta):
        abort(404)
    if not _adult_ok_for(meta, meta.get("title", ""), meta.get("category", "")):
        abort(404)
    return send_from_directory(PROMPT_EXAMPLE_DIR, name, mimetype="image/webp")


@app.post("/api/prompts/example")
def api_prompt_example_upload():
    name = str(request.form.get("name") or "")
    up = request.files.get("file")
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.txt", name) or not (PROMPT_DIR / name).is_file():
        return jsonify({"error": "提示词不存在"}), 404
    with PROMPT_META_LOCK:
        if not _prompt_entry_editable(_read_prompt_meta().get(name, {})):
            return jsonify({"error": "无权修改该提示词"}), 403
    if not up or not up.filename:
        return jsonify({"error": "缺少图片"}), 400
    try:
        from PIL import Image
        PROMPT_EXAMPLE_DIR.mkdir(parents=True, exist_ok=True)
        with Image.open(up.stream) as im:
            im = im.convert("RGB")
            im.thumbnail((1200, 1200))
            im.save(PROMPT_EXAMPLE_DIR / f"{Path(name).stem}.webp", "WEBP", quality=88)
    except Exception:  # noqa: BLE001
        return jsonify({"error": "保存示例图失败"}), 500
    return jsonify({"ok": True, "url": f"api/prompts/example/{Path(name).stem}.webp"})


@app.post("/api/prompts/delete")
def api_prompt_delete():
    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or "")
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.txt", name):
        return jsonify({"error": "提示词名不合法"}), 400
    p = PROMPT_DIR / name
    if not p.is_file():
        return jsonify({"error": "提示词不存在"}), 404
    with PROMPT_META_LOCK:
        if not _prompt_entry_editable(_read_prompt_meta().get(name, {})):
            return jsonify({"error": "无权删除该提示词"}), 403
        p.unlink()
        meta = _read_prompt_meta()
        meta.pop(name, None)
        _write_prompt_meta(meta)
    (PROMPT_EXAMPLE_DIR / f"{Path(name).stem}.webp").unlink(missing_ok=True)
    return jsonify({"ok": True})


@app.post("/api/prompts/example/delete")
def api_prompt_example_delete():
    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or "")
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.txt", name):
        return jsonify({"error": "提示词名不合法"}), 400
    if not _prompt_entry_editable(_read_prompt_meta().get(name, {})):
        return jsonify({"error": "无权修改该提示词"}), 403
    (PROMPT_EXAMPLE_DIR / f"{Path(name).stem}.webp").unlink(missing_ok=True)
    return jsonify({"ok": True})


RECOVER_PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>恢复真人示例</title>
<style>
body{margin:0;background:#141519;color:#e9ebef;font:14px/1.6 system-ui,-apple-system,"Segoe UI",sans-serif;padding:24px}
h2{margin:0 0 8px}.hint{color:#9aa1ac;font-size:12px;margin-bottom:16px}
button{padding:9px 16px;border:1px solid #4a505b;border-radius:9px;background:#2a2e36;color:#fff;cursor:pointer}
button:disabled{opacity:.5;cursor:default}
#log{margin-top:16px;display:flex;flex-direction:column;gap:6px;font-size:13px}
.ok{color:#8fd4cf}.bad{color:#e08f8f}.row{display:flex;gap:8px}
</style></head><body>
<h2>恢复真人示例</h2>
<div class="hint">从当前浏览器缓存按旧地址读取真实照片，只上传大于 5KB 的图，保存到 examples_source，不覆盖线上白模。</div>
<button id="go">开始恢复</button><div id="log"></div>
<script>
const items=[
 {stem:'edit_preset',name:'去衣',v:'1796388336'},
 {stem:'faceswap_preset',name:'换脸',v:'1796390172'},
 {stem:'prompt_20261202_212441',name:'组合',v:'1796389450'},
 {stem:'prompt_20261202_215609',name:'蕾丝',v:'1796394820'},
 {stem:'prompt_20261202_221833',name:'上衣',v:'1796388814'},
 {stem:'taws_v13_massage',name:'按摩',v:'1796389216'},
 {stem:'taws_v13_shower',name:'洗澡',v:'1796389270'},
 {stem:'thesealpacas_v2_selfie',name:'自拍',v:'1796389773'}
];
const log=document.getElementById('log');
function say(name,text,cls){const d=document.createElement('div');d.className='row '+cls;d.textContent=name+'：'+text;log.appendChild(d);}
document.getElementById('go').onclick=async()=>{
 const btn=document.getElementById('go');btn.disabled=true;btn.textContent='恢复中…';
 for(const it of items){
   try{
     const r=await fetch('api/prompts/example/'+it.stem+'.webp?v='+it.v,{cache:'only-if-cached',mode:'same-origin'});
     if(!r.ok) throw new Error('缓存未命中');
     const b=await r.blob();
     if(b.size<5000) throw new Error('只拿到 '+b.size+' 字节，可能已是白模');
     const fd=new FormData();fd.append('stem',it.stem);fd.append('file',b,it.stem+'.webp');
     const up=await fetch('api/prompts/example/recover',{method:'POST',body:fd});
     const j=await up.json().catch(()=>({}));
     if(!up.ok) throw new Error(j.error||('HTTP '+up.status));
     say(it.name,'已恢复 '+b.size+' 字节','ok');
   }catch(e){say(it.name,e.message||e,'bad');}
 }
 btn.textContent='完成';btn.disabled=false;
};
</script></body></html>"""


@app.get("/recover")
def recover_page():
    return app.response_class(RECOVER_PAGE, mimetype="text/html")


@app.post("/api/prompts/example/recover")
def api_prompt_example_recover():
    stem = str(request.form.get("stem") or "")
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+", stem) or not (PROMPT_DIR / (stem + ".txt")).is_file():
        return jsonify({"error": "提示词不存在"}), 404
    up = request.files.get("file")
    if not up:
        return jsonify({"error": "缺少图片"}), 400
    data = up.read()
    if len(data) < 5000 or len(data) > 15 * 1024 * 1024:
        return jsonify({"error": "图片大小异常"}), 400
    try:
        with Image.open(io.BytesIO(data)) as im:
            im.verify()
    except Exception:  # noqa: BLE001
        return jsonify({"error": "图片无效"}), 400
    PROMPT_EXAMPLE_SOURCE_DIR.mkdir(parents=True, exist_ok=True)
    (PROMPT_EXAMPLE_SOURCE_DIR / f"{stem}.webp").write_bytes(data)
    return jsonify({"ok": True, "bytes": len(data)})


@app.get("/api/loras")
def api_loras():
    platform = request.args.get("platform", "vast")
    instance_id = request.args.get("instance_id", "")
    names, refreshing = _available_loras(platform, instance_id)
    out = [{"file": "none", "label": "无 LoRA（原版底模）", "strength": 1.0,
            "cfg": DEFAULT_CFG, "steps": DEFAULT_STEPS,
            "width": DEFAULT_W, "height": DEFAULT_H, "available": True}]
    out += [{**p, "available": True if names is None else p["file"] in names}
            for p in LORA_PRESETS]
    return jsonify({"loras": out, "available_known": names is not None, "refresh_pending": refreshing})


@app.post("/api/power")
def api_power():
    data = request.get_json(silent=True) or {}
    platform = str(data.get("platform") or "vast").strip()
    if platform == "vast":
        instance_id = str(data.get("instance_id") or "").strip()
        if not instance_id:
            return jsonify({"error": "缺少实例 ID"}), 400
        p = subprocess.run([VAST, "stop", "instance", instance_id],
                           capture_output=True, text=True, timeout=180)
        if p.returncode != 0:
            return jsonify({"error": f"远端关机失败: {(p.stderr or p.stdout).strip()[:200]}"}), 500
        return jsonify({"ok": True, "message": f"实例 {instance_id} 已关机"})
    if platform == "autodl":
        try:
            return jsonify({"ok": True, "message": autodl_power_off()})
        except Exception as exc:  # noqa: BLE001
            return jsonify({"error": str(exc)[:250]}), 400
    return jsonify({"error": "未知平台"}), 400


def _pose_labels() -> dict:
    if POSE_LABELS_FILE.is_file():
        try:
            return json.loads(POSE_LABELS_FILE.read_text(encoding="utf-8"))
        except ValueError:
            return {}
    return {}


_AUTODL_POSES_LOCK = threading.Lock()
_AUTODL_POSES_CACHE: dict = {"at": 0.0, "groups": None}


def _seg_slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(s).lower()).strip("_")


def _vnccs_repo_titles(root: Path) -> dict[str, str]:
    """目录名 -> 仓库显示名（MIUProject__X -> MIUProject/X）。"""
    titles: dict[str, str] = {}
    try:
        data = json.loads((root / "repositories.user.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return titles
    for repo in data.get("repositories") or []:
        repo_id = str(repo.get("repo_id") or "").strip()
        if repo_id:
            titles[repo_id.replace("/", "__")] = repo_id
    return titles


def vnccs_local_poses() -> list[dict]:
    """扫描本机 VNCCS 姿势库，返回与 GPU list 接口同形的记录。"""
    root = VNCCS_LOCAL_LIB
    if not root.is_dir():
        return []
    titles = _vnccs_repo_titles(root)
    poses: list[dict] = []
    for repo_dir in sorted(p for p in root.iterdir()
                           if p.is_dir() and not p.name.startswith(".")):
        repo = titles.get(repo_dir.name) or repo_dir.name.replace("__", "/")
        base = repo_dir / "poses" if (repo_dir / "poses").is_dir() else repo_dir
        for cat_dir in sorted(p for p in base.iterdir() if p.is_dir()):
            for f in sorted(cat_dir.glob("*.webp")):
                poses.append({
                    "repository": repo,
                    "repository_path": repo_dir.name,
                    "category": cat_dir.name,
                    "category_path": cat_dir.name,
                    "name": f.stem,
                })
    return poses


def _pose_groups_from_records(poses: list[dict]) -> list[dict]:
    buckets: dict[str, dict] = {}
    for p in poses:
        repo = p.get("repository") or "其他"
        cat = p.get("category") or "未分类"
        name = p.get("name") or ""
        if not name:
            continue
        rp = p.get("repository_path") or repo
        cp = p.get("category_path") or cat
        key = f"{_seg_slug(rp)}/{_seg_slug(cp)}/{_seg_slug(name)}"
        g = buckets.setdefault(repo, {"key": repo, "label": repo, "items": []})
        g["items"].append({
            "key": key, "label": name, "category": cat,
            "thumb": {"repo": rp, "cat": cp, "name": name,
                      "local": repo == "local_user_poses"},
        })
    return list(buckets.values())


def autodl_pose_groups() -> list[dict]:
    """读取 VNCCS 姿势库，缓存 5 分钟。

    优先本机 ``data/vnccs_poses``，只有本机副本缺失时才回源实例，
    所以 GPU 关机也能浏览和选取姿势。
    """
    now = time.time()
    with _AUTODL_POSES_LOCK:
        if _AUTODL_POSES_CACHE["groups"] and now - _AUTODL_POSES_CACHE["at"] < 300:
            return _AUTODL_POSES_CACHE["groups"]
    poses = vnccs_local_poses()
    if not poses:
        cfg = autodl_config()
        rc, out, err = _ssh(
            cfg["host"], cfg["port"],
            "curl -s -m 20 http://127.0.0.1:8188/vnccs/pose_library/list",
            timeout=60,
        )
        if rc != 0 or not out.strip():
            raise RuntimeError(f"读取实例姿势库失败: {(err or out).strip()[:150]}")
        poses = json.loads(out).get("poses") or []
    groups = _pose_groups_from_records(poses)
    with _AUTODL_POSES_LOCK:
        _AUTODL_POSES_CACHE.update(at=now, groups=groups)
    return groups


@app.get("/api/pose_thumb")
def api_pose_thumb():
    repo = request.args.get("repo", "")
    cat = request.args.get("cat", "")
    name = request.args.get("name", "")
    local = request.args.get("local") == "1"
    if not (repo and cat and name):
        abort(400)
    for part in (repo, cat, name):
        if part in (".", "..") or "/" in part or "\\" in part:
            abort(400)
    rel = f"{repo}/{cat}/{name}.webp" if local else f"{repo}/poses/{cat}/{name}.webp"
    for base in (VNCCS_LOCAL_LIB, POSE_THUMBS):
        if (base / rel).is_file():
            return send_from_directory(base, rel, mimetype="image/webp")
    cfg = autodl_config()
    dst = POSE_THUMBS / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        _scp_down(cfg["host"], cfg["port"], f"{AUTODL_POSELIB_DIR}/{rel}",
                  str(dst), timeout=60)
    except Exception:  # noqa: BLE001
        abort(404)
    return send_from_directory(POSE_THUMBS, rel, mimetype="image/webp")


@app.post("/api/pose_import")
def api_pose_import():
    data = request.get_json(silent=True) or {}
    repo = str(data.get("repo") or "")
    cat = str(data.get("cat") or "")
    name = str(data.get("name") or "")
    local = bool(data.get("local"))
    if not (repo and cat and name):
        return jsonify({"error": "缺少姿势信息"}), 400
    for part in (repo, cat, name):
        if part in (".", "..") or "/" in part or "\\" in part:
            return jsonify({"error": "姿势名不合法"}), 400
    rel = f"{repo}/{cat}/{name}.webp" if local else f"{repo}/poses/{cat}/{name}.webp"
    safe = re.sub(r"[^A-Za-z0-9_.\-]+", "_", f"vnccs_{repo}_{cat}_{name}")[:90]
    fname = f"{safe}.webp"
    dest = REF_POSE_DIR / fname
    thumb = REF_POSE_THUMB_DIR / f"{Path(fname).stem}.webp"
    REF_POSE_DIR.mkdir(parents=True, exist_ok=True)
    REF_POSE_THUMB_DIR.mkdir(parents=True, exist_ok=True)
    if not dest.is_file():
        src = VNCCS_LOCAL_LIB / rel
        if src.is_file():
            shutil.copy2(src, dest)
        else:
            cfg = autodl_config()
            try:
                _scp_down(cfg["host"], cfg["port"], f"{AUTODL_POSELIB_DIR}/{rel}", str(dest), timeout=120)
            except Exception as exc:  # noqa: BLE001
                return jsonify({"error": f"取回姿势失败: {str(exc)[:150]}"}), 502
    if not thumb.is_file():
        try:
            from PIL import Image
            with Image.open(dest) as im:
                im = im.convert("RGB")
                im.thumbnail((160, 160))
                im.save(thumb, "WEBP", quality=80)
        except Exception:  # noqa: BLE001
            pass
    return jsonify({"ok": True, "name": fname, "label": name,
                    "category": cat, "repo": repo})


@app.get("/api/poses")
def api_poses():
    if not _adult_access():
        return jsonify({"groups": []})
    if request.args.get("platform") == "autodl":
        try:
            return jsonify({"groups": autodl_pose_groups(), "source": "autodl"})
        except Exception as exc:  # noqa: BLE001
            return jsonify({"groups": [], "source": "autodl",
                            "error": str(exc)[:150]})
    labels = _pose_labels()
    group_labels = labels.get("__groups__", {})
    buckets: dict[str, list[dict]] = {}
    if POSE_LIB.is_dir():
        for path in sorted(POSE_LIB.rglob("*.json")):
            rel = path.relative_to(POSE_LIB)
            parts = rel.parts
            group = parts[0] if len(parts) > 1 else "other"
            short = rel.stem

            def _slug(s: str) -> str:
                return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")

            # 本地姿势用三段全键，避免与姿势库仓库里的同名姿势冲突
            if len(parts) >= 3 and parts[0] == "local_user_poses":
                key = f"{_slug(parts[0])}/{_slug(parts[1])}/{_slug(short)}"
            else:
                key = _slug(short)
            buckets.setdefault(group, []).append(
                {"key": key, "label": labels.get(short) or short}
            )
    groups = [
        {"key": g, "label": group_labels.get(g, g), "items": items}
        for g, items in buckets.items()
    ]
    return jsonify({"groups": groups})


def _save_upload(field: str, folder: Path, prefix: str) -> str | None:
    up = request.files.get(field)
    if not up or not up.filename:
        return None
    suffix = Path(up.filename).suffix.lower()
    if suffix not in (".png", ".jpg", ".jpeg", ".webp"):
        raise ValueError(f"不支持的图片格式 {suffix}")
    dest = folder / f"{prefix}{suffix}"
    up.save(dest)
    return str(dest)


def _lib_image_ref(field: str, directory: Path) -> str | None:
    name = (request.form.get(field) or "").strip()
    if not name:
        return None
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.(png|webp)", name):
        raise ValueError("素材名不合法")
    p = directory / name
    if not p.is_file():
        raise ValueError("素材不存在")
    return str(p)


def _stage_output_first_frame(file: str, folder: Path) -> str:
    if not re.fullmatch(r"[\w.-]+/[\w.-]+\.(png|webp|jpe?g)", file, flags=re.ASCII | re.IGNORECASE):
        raise ValueError("首帧图片路径不合法")
    job_id, _ = file.split("/", 1)
    joined = safe_join(str(OUT_DIR), file)
    with JOBS_LOCK:
        job = _job_for_output(job_id, file)
        if joined is None or not job or not can_access_job(g.user, job) or not any(
            item.get("status") == "done" and item.get("file") == file for item in job.get("items", [])
        ):
            raise ValueError("首帧图片不存在")
    dest = folder / f"source{Path(joined).suffix.lower()}"
    try:
        shutil.copyfile(joined, dest)
    except FileNotFoundError as exc:
        raise ValueError("首帧图片不存在") from exc
    return str(dest)


@app.post("/api/studio/jobs")
def api_studio_create():
    if g.user.get("status") != "active":
        if g.user.get("status") == "pending":
            return jsonify({"error": "账号尚未开通，请先在个人设置验证邮箱（验证后自动开通并赠送 10 积分），或使用兑换码激活"}), 403
        return jsonify({"error": "账号已被封禁"}), 403
    quota_err = _check_storage_quota(g.user)
    if quota_err:
        return quota_err
    mode = request.form.get("mode", "compose").strip()
    use_nowpay = request.form.get("payment") == "nowpay"
    nowpay_request_id = request.form.get("nowpay_request_id", "")
    if use_nowpay and mode == "i2v":
        return jsonify({"error": "生图次数仅适用于图片任务"}), 400
    if use_nowpay and request.headers.get("X-CSRF-Token") != USER_STORE.csrf_from_session(
        request.cookies.get(SESSION_COOKIE, "")
    ):
        return jsonify({"error": "CSRF 校验失败"}), 403
    if use_nowpay and NOWPAY is None:
        return jsonify({"error": "生图次数包暂不可用"}), 503
    if use_nowpay and not NOWPAY_REQUEST_ID.fullmatch(nowpay_request_id):
        return jsonify({"error": "无效的生图请求编号"}), 400
    generic = mode == "compose" and request.form.get("reference_layout") == "generic"
    prompt = (request.form.get("prompt") or "").strip()[:2000]
    prompt_template = (request.form.get("prompt_template") or "").strip()[:300]
    negative = (request.form.get("negative") or "").strip()[:500]
    identity_label = (request.form.get("identity_label") or "").strip()[:200]
    pose_label = (request.form.get("pose_label") or "").strip()[:200]
    source_label = (request.form.get("source_label") or "").strip()[:200]
    target_label = (request.form.get("target_label") or "").strip()[:200]
    outfit_label = (request.form.get("outfit_label") or "").strip()[:200]
    image3_label = (request.form.get("image3_label") or "").strip()[:200]
    end_label = (request.form.get("end_label") or "").strip()[:200]
    ratio = request.form.get("ratio", "3:4").strip()
    width, height = STUDIO_RATIOS.get(ratio, STUDIO_RATIOS["3:4"])
    video_meta = {}
    requested_seconds = 0.0
    if mode == "i2v":
        video_model = (request.form.get("video_model") or "").strip() or "minimax"
        if video_model != "minimax":
            return jsonify({"error": "当前仅支持 MiniMax H3 视频生成"}), 400
        video_size = (request.form.get("video_size") or "").strip() or "448p"
        if video_size not in MINIMAX_VIDEO_STEPS:
            return jsonify({"error": "MiniMax 支持 448p 或 544p"}), 400
        video_orient = (request.form.get("orientation") or "auto").strip()
        if video_orient not in ("auto", "landscape", "portrait", "square"):
            video_orient = "auto"
        try:
            requested_seconds = float(request.form.get("duration") or "3")
        except ValueError:
            requested_seconds = 0.0
        if not 1 <= requested_seconds <= 5:
            return jsonify({"error": "请输入 1 到 5 秒的单段时长"}), 400
        target_frames = requested_seconds * MINIMAX_VIDEO_FPS
        video_length = 5 + 17 * int((target_frames - 5) / 17 + 0.5)
        video_seconds = round(video_length / MINIMAX_VIDEO_FPS, 2)
        video_meta = {"video_size": video_size, "duration": video_seconds,
                      "length": video_length, "video_model": video_model}
    try:
        count = max(1, min(4, int(request.form.get("count", "1"))))
    except ValueError:
        count = 1
    lora = (request.form.get("lora") or ("none" if mode == "i2v" else LORA)).strip()
    if lora == "none":
        lora_file = ""
        lora_preset = {"strength": 1.0, "cfg": DEFAULT_CFG, "steps": DEFAULT_STEPS}
    else:
        if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.safetensors", lora):
            return jsonify({"error": "LoRA 文件名不合法"}), 400
        lora_file = lora
        lora_preset = next((p for p in LORA_PRESETS if p["file"] == lora), LORA_PRESETS[0])

    def _adv_num(name: str, default: float, lo: float, hi: float) -> float:
        raw = request.form.get(name)
        if raw in (None, ""):
            return default
        try:
            v = float(raw)
        except (TypeError, ValueError):
            return default
        return max(lo, min(hi, v))

    lora_strength = _adv_num("lora_strength", lora_preset["strength"], 0.0, 2.0)
    steps = int(_adv_num("steps", lora_preset["steps"], 1, 100))
    lora_cfg = lora_preset["cfg"]
    model_key = (request.form.get("model") or "noct").strip()
    model_key = MODEL_ALIASES.get(model_key, model_key)
    if model_key not in QWEN_MODELS:
        return jsonify({"error": "未知底模"}), 400
    model_file = QWEN_MODELS[model_key][1]
    need_model = lora_preset.get("model") if lora_file else None
    if need_model and need_model != model_key:
        return jsonify({"error": f"该 LoRA 仅支持 {QWEN_MODELS[need_model][0]} 底模"}), 400
    seed_mode = request.form.get("seed_mode", "random")
    seed = None
    if seed_mode == "fixed":
        try:
            seed = int(request.form.get("seed", ""))
        except ValueError:
            return jsonify({"error": "固定 seed 需要数字"}), 400
    platform = request.form.get("platform", "autodl")
    if platform == "autodl":
        cfg = autodl_config()
        instance_id = f"{cfg['host']}:{cfg['port']}"
        try:
            rc, _, _ = _ssh(cfg["host"], cfg["port"], "true", timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            rc = 1
        if rc:
            if use_nowpay:
                # A retry after a lost response may already have been queued while the GPU was online.
                with JOBS_LOCK:
                    previous = next((job["id"] for job in JOBS.values()
                                     if job.get("owner_id") == g.user["id"]
                                     and job.get("nowpay_request_id") == nowpay_request_id), None)
                if previous:
                    return jsonify({"job_id": previous})
            return jsonify({"error": "GPU 离线，任务未加入队列", "code": "gpu_offline"}), 503
    else:
        instance_id = (request.form.get("instance_id") or "").strip()
        if not instance_id:
            return jsonify({"error": "缺少实例 ID"}), 400

    job_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    folder = TMP_DIR / job_id
    folder.mkdir(parents=True, exist_ok=True)
    try:
        first_library = REF_POSE_DIR if generic and request.form.get("image1_library") == "pose" else REF_PORTRAIT_DIR
        second_library = REF_PORTRAIT_DIR if generic and request.form.get("image2_library") == "avatar" else REF_POSE_DIR
        identity = _save_upload("identity_image", folder, "identity") or \
            _lib_image_ref("identity_ref", first_library)
        pose = _save_upload("pose_image", folder, "pose") or \
            _lib_image_ref("pose_ref", second_library)
        if generic:
            import shutil
            def stage_ref(path, field, slot):
                if not path or not request.form.get(field) or Path(path).parent == folder:
                    return path
                staged = folder / (slot + Path(path).suffix)
                shutil.copyfile(path, staged)
                return str(staged)

            identity = stage_ref(identity, "identity_ref", "image1")
            pose = stage_ref(pose, "pose_ref", "image2")
        target = _save_upload("target_image", folder, "target")
        source_output = request.form.get("source_output", "") if mode == "i2v" else ""
        source = (_stage_output_first_frame(source_output, folder) if source_output else
                  _save_upload("source_image", folder, "source"))
        end_image = _save_upload("end_image", folder, "end")
        outfit_ref = _save_upload("outfit_image", folder, "outfit") if mode == "smart_pose" else (
            _save_upload("image3", folder, "image3") if generic else None)
        edit_outfits = [_save_upload(f"edit_outfit_{i}", folder, f"edit_outfit_{i}") for i in (1, 2)] if mode == "edit" else []
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    if mode == "i2v":
        if platform != "autodl":
            return jsonify({"error": "视频生成需要可用的后端实例"}), 400
        if not source and end_image:
            return jsonify({"error": "使用尾帧前请先上传首帧图"}), 400
        if not prompt:
            return jsonify({"error": "请输入视频提示词"}), 400
        route = "i2v"
        orient = video_orient
        if orient == "auto":
            orient = "landscape"
        if video_orient == "auto" and source:
            try:
                from PIL import Image
                with Image.open(source) as im:
                    sw, sh = im.size
                orient = "portrait" if sh > sw else "landscape"
            except Exception:  # noqa: BLE001
                orient = "landscape"
        video_meta["orientation"] = orient
        width, height = VIDEO_SIZES[video_size][orient]
        allowed_steps = MINIMAX_VIDEO_STEPS[video_size]
        try:
            steps = int(request.form.get("steps") or allowed_steps[-1])
        except ValueError:
            steps = 0
        if steps not in allowed_steps:
            return jsonify({"error": "448p 支持 3 步，544p 支持 4 或 8 步"}), 400
        if video_length != 73 and steps == 8:
            return jsonify({"error": "544p／8 步目前仅支持 3 秒"}), 400
        lora_cfg = MINIMAX_VIDEO_CFG
        count = 1
        base_item = {"prompt": prompt, "negative": negative}
        if source:
            base_item["image"] = source
        if source_label:
            base_item["source_label"] = source_label
        if end_image:
            base_item["end_image"] = end_image
        if end_label:
            base_item["end_label"] = end_label
    elif mode == "edit":
        if not source:
            return jsonify({"error": "请上传要修改的原图"}), 400
        if not prompt and not any(edit_outfits):
            return jsonify({"error": "请输入修改提示词"}), 400
        route = "edit"
        if any(edit_outfits):
            references = [(slot, file) for slot, file in enumerate(edit_outfits, 1) if file]
            image_labels = "、".join(f"服装参考图{slot}（<image {index}>）"
                                     for index, (slot, _) in enumerate(references, 2))
            instruction = (f"以原图（<image 1>）为基础，只替换服装。参考{image_labels}的款式、颜色、花纹和材质，"
                           "保留原图人物身份、姿势、背景和构图。")
            prompt = instruction + ("\n" + prompt if prompt else "")
        base_item = {"prompt": prompt, "image": source}
        if source_label:
            base_item["source_label"] = source_label
        if outfit_label:
            base_item["outfit_label"] = outfit_label
        if any(edit_outfits):
            for key, (_, file) in zip(("pose_ref", "outfit_ref"), references):
                base_item[key] = file
    elif mode == "faceswap":
        if not identity:
            return jsonify({"error": "请选择或上传身份头像"}), 400
        if not target:
            return jsonify({"error": "请上传目标人物图"}), 400
        route = "faceswap"
        base_item = {"image": identity, "pose_ref": target}
        if identity_label:
            base_item["identity_label"] = identity_label
        if target_label:
            base_item["target_label"] = target_label
        if prompt:
            base_item["prompt"] = prompt
    elif mode == "smart_pose":
        if not identity or not pose:
            return jsonify({"error": "智能姿势需要头像参考图和姿势参考图"}), 400
        if not prompt:
            return jsonify({"error": "缺少智能姿势提示词"}), 400
        route = "compose_both"
        base_item = {"image": identity, "pose_ref": pose, "prompt": prompt, "smart_pose": True}
        base_item["identity_label"] = identity_label
        base_item["pose_label"] = pose_label
        if outfit_ref:
            base_item["outfit_ref"] = outfit_ref
            if outfit_label:
                base_item["outfit_label"] = outfit_label
            prompt += "\n服装参考图（<image 3>）：仅参考服装款式、颜色、花纹和材质；人物以图2为准，动作以图1为准。"
            base_item["prompt"] = prompt
        lora_cfg = COMPOSE_BOTH_NEGATIVE_CFG if negative else 1.0
        if negative:
            base_item["negative"] = negative
    elif generic and (identity or pose or outfit_ref):
        route = "compose_reference"
        if not prompt:
            return jsonify({"error": "请输入提示词，说明如何使用参考图"}), 400
        base_item = {"prompt": prompt}
        if identity:
            base_item["image"] = identity
            base_item["identity_label"] = identity_label
        if pose:
            base_item["pose_ref"] = pose
            base_item["pose_label"] = pose_label
        if outfit_ref:
            base_item["outfit_ref"] = outfit_ref
            base_item["outfit_label"] = outfit_label or image3_label
        if negative and lora_cfg > 1.0:
            base_item["negative"] = negative
    elif mode == "compose":
        if identity and pose:
            route = "compose_both"
            base_item = {"image": identity, "pose_ref": pose, "prompt": prompt}
            lora_cfg = 1.0
            if negative:
                base_item["negative"] = negative
                lora_cfg = COMPOSE_BOTH_NEGATIVE_CFG
        elif identity:
            route = "compose_identity"
            base_item = {"image": identity, "prompt": prompt}
            lora_cfg = COMPOSE_IDENTITY_CFG
            if negative:
                base_item["negative"] = negative
        elif pose:
            route = "compose_pose"
            base_item = {"pose_ref": pose, "prompt": prompt}
        else:
            if not prompt:
                return jsonify({"error": "请选择头像/姿势，或填写提示词"}), 400
            route = "compose_none"
            base_item = {"prompt": prompt}
            if negative and lora_cfg > 1.0:
                base_item["negative"] = negative
        base_item["identity_label"] = identity_label
        base_item["pose_label"] = pose_label
        if image3_label:
            base_item["image3_label"] = image3_label
        if outfit_label:
            base_item["outfit_label"] = outfit_label
    else:
        return jsonify({"error": "未知模式"}), 400

    batch = count if (route in ("compose_none", "t2i") and platform == "autodl" and count > 1) else 1

    def _name(p: str | None) -> str | None:
        return Path(p).name if p else None

    meta = {
        "mode": mode, "route": route, "prompt": prompt,
        "prompt_template": prompt_template,
        "ratio": ratio, "width": width, "height": height,
        "lora": lora_file, "lora_strength": lora_strength, "steps": steps, "cfg": lora_cfg,
        "seed_mode": seed_mode, "seed": seed,
        "identity": _name(identity), "pose": _name(pose),
        "target": _name(target), "source": _name(source),
        "end_image": _name(end_image),
        "outfit_ref": _name(outfit_ref),
        "identity_label": identity_label, "pose_label": pose_label,
        "source_label": source_label, "target_label": target_label,
        "outfit_label": outfit_label, "image3_label": image3_label, "end_label": end_label,
        "model": model_file, "model_key": model_key,
        **video_meta,
    }
    if mode in ("compose", "smart_pose", "i2v"):
        meta["negative"] = negative
        meta["negative_applied"] = bool(base_item.get("negative"))
    if generic:
        meta["reference_layout"] = "generic"
    for slot, outfit in enumerate(edit_outfits, 1):
        if outfit:
            meta[f"edit_outfit_{slot}"] = _name(outfit)
    items = [dict(base_item, status="pending") for _ in range(count)]
    job = {
        "id": job_id,
        "owner_id": g.user["id"],
        "instance": instance_id,
        "platform": platform,
        "route": route,
        "mode": mode,
        "params": {"lora": lora_file, "lora_strength": lora_strength, "steps": steps,
                   "cfg": lora_cfg, "width": width, "height": height, "model": model_file,
                   "length": video_meta.get("length"), "video_model": video_meta.get("video_model"),
                   "batch": batch,
                   "sampler": lora_preset.get("sampler") or "er_sde",
                   "scheduler": lora_preset.get("scheduler") or "beta"},
        "meta": meta,
        "seed_mode": seed_mode,
        "seed": seed,
        "stop_after": False,
        "status": "queued",
        "error": None,
        "total": len(items),
        "done": 0,
        "failed": 0,
        "created": datetime.now().isoformat(timespec="seconds"),
        "items": items,
    }
    if use_nowpay:
        job["nowpay_image"] = True
        job["nowpay_request_id"] = nowpay_request_id
        try:
            reserved_id = NOWPAY_STORE.reserve(job, NOWPAY)
        except NowPayError as exc:
            return _nowpay_error(exc)
        if reserved_id != job_id:
            return jsonify({"job_id": reserved_id})
        try:
            _enqueue_generation(job)
        except Exception:  # noqa: BLE001
            app.logger.exception("Unable to queue Vibe Pay image job %s", job_id)
            with JOBS_LOCK:
                job["status"] = "failed"
                job["error"] = "任务入队失败，生图次数已保留"
                JOBS[job_id] = job
            _save_jobs()
            return jsonify({"error": job["error"]}), 500
        return jsonify({"job_id": job_id, "total": len(items), "platform": platform,
                        "instance": instance_id, **_generation_position(job)})
    payment_error = _enqueue_with_credits(job, requested_seconds)
    if payment_error:
        return payment_error
    return jsonify({"job_id": job_id, "total": len(items), "platform": platform,
                    "instance": instance_id, **_generation_position(job)})


@app.route("/api/library/favorites", methods=["GET", "POST"])
def api_library_favorites():
    user_id = g.user["id"]
    with contextlib.closing(USER_STORE.connect()) as con:
        if request.method == "GET":
            rows = con.execute(
                "SELECT kind, item_key FROM library_favorites WHERE user_id=?", (user_id,)
            ).fetchall()
            return jsonify({"favorites": [dict(row) for row in rows]})
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "收藏参数不合法"}), 400
        kind, key, saved = data.get("kind"), data.get("key"), data.get("saved")
        if (kind not in ("avatar", "pose", "costume", "prompt")
                or not isinstance(key, str) or not 1 <= len(key) <= 512
                or not isinstance(saved, bool)):
            return jsonify({"error": "收藏参数不合法"}), 400
        with con:
            if saved:
                con.execute("INSERT OR IGNORE INTO library_favorites VALUES (?, ?, ?)",
                            (user_id, kind, key))
            else:
                con.execute("DELETE FROM library_favorites WHERE user_id=? AND kind=? AND item_key=?",
                            (user_id, kind, key))
    return jsonify({"ok": True, "saved": saved})


@app.post("/api/library/save")
def api_library_save():
    quota_err = _check_storage_quota(g.user)
    if quota_err:
        return quota_err
    data = request.get_json(silent=True) or {}
    job_id = str(data.get("job_id") or "")
    file = str(data.get("file") or "")
    kind = str(data.get("type") or "")
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job or not can_access_job(g.user, job):
        return jsonify({"error": "结果图不存在"}), 404
    src = OUT_DIR / job_id / file
    if not src.is_file():
        return jsonify({"error": "结果图不存在"}), 404
    stamp = int(time.time())
    if kind == "avatar":
        REF_PORTRAIT_DIR.mkdir(parents=True, exist_ok=True)
        name = f"user_{stamp}_{uuid.uuid4().hex[:6]}.webp"
        try:
            from PIL import Image
            with Image.open(src) as im:
                im.convert("RGB").save(REF_PORTRAIT_DIR / name, "WEBP", quality=92)
        except Exception:  # noqa: BLE001
            return jsonify({"error": "写入头像库失败"}), 500
        _update_portrait_meta(Path(name).stem, {
            "标题": f"个人补充 {stamp}", "分区": "个人补充",
            "发长": "未标注", "发型名称": "",
            "owner_id": g.user["id"], "visibility": "private",
        })
        _invalidate_storage_cache(g.user["id"])
        return jsonify({"ok": True, "name": name})
    if kind == "pose":
        REF_POSE_DIR.mkdir(parents=True, exist_ok=True)
        REF_POSE_THUMB_DIR.mkdir(parents=True, exist_ok=True)
        name = f"user_{stamp}_{uuid.uuid4().hex[:6]}.png"
        import shutil
        shutil.copy2(src, REF_POSE_DIR / name)
        _update_pose_meta(Path(name).stem, {
            "owner_id": g.user["id"], "visibility": "private",
            "分类": "个人补充",
        })
        try:
            from PIL import Image
            with Image.open(src) as im:
                im = im.convert("RGB")
                im.thumbnail((160, 160))
                im.save(REF_POSE_THUMB_DIR / f"{Path(name).stem}.webp", "WEBP", quality=80)
        except Exception:  # noqa: BLE001
            pass
        return jsonify({"ok": True, "name": name})
    return jsonify({"error": "未知类型"}), 400


@app.post("/api/library/delete")
def api_library_delete():
    data = request.get_json(silent=True) or {}
    kind = str(data.get("type") or "")
    name = str(data.get("name") or "")
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.(webp|png)", name):
        return jsonify({"error": "素材名不合法"}), 400
    if kind == "avatar":
        target = REF_PORTRAIT_DIR / name
    elif kind == "pose":
        target = REF_POSE_DIR / name
    else:
        return jsonify({"error": "未知类型"}), 400
    if not target.is_file():
        return jsonify({"error": "素材不存在"}), 404
    meta = _portrait_meta() if kind == "avatar" else _pose_meta()
    if not _ref_item_editable(meta.get(Path(name).stem, {})):
        return jsonify({"error": "无权删除该素材"}), 403
    owner_id = (meta.get(Path(name).stem, {}) or {}).get("owner_id") or g.user["id"]
    target.unlink()
    if kind == "pose":
        (REF_POSE_THUMB_DIR / f"{Path(name).stem}.webp").unlink(missing_ok=True)
    _invalidate_storage_cache(owner_id)
    return jsonify({"ok": True})


@app.get("/api/ref_costumes")
def api_ref_costumes():
    metadata = _read_costume_metadata()
    files = [path for path in REF_COSTUME_DIR.glob("*.webp")
             if re.fullmatch(r"[a-f0-9]{24}\.webp", path.name) and path.is_file()
             and _ref_item_visible(metadata.get(path.stem, {}))
             and (_adult_access() or not _costume_text_adult(
                 metadata.get(path.stem, {}).get("label"), metadata.get(path.stem, {}).get("prompt")))]
    files.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    visible_meta = {k: {**v, **_ref_access_fields(v)} for k, v in metadata.items()
                    if _ref_item_visible(v)
                    and (_adult_access() or not _costume_text_adult(v.get("label"), v.get("prompt")))}
    return jsonify({"costumes": [{"name": path.name, "label": f"个人服装 · {path.stem[:6]}"} for path in files],
                    "metadata": visible_meta, "outfits": _list_costume_outfits()})


def _ensure_costume_outfit_schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS outfits (
        id TEXT PRIMARY KEY, details TEXT NOT NULL, preview BLOB NOT NULL, updated REAL NOT NULL
    )""")


def _list_costume_outfits() -> list:
    if not COSTUME_OUTFIT_DB.is_file():
        return []
    with sqlite3.connect(COSTUME_OUTFIT_DB) as db:
        _ensure_costume_outfit_schema(db)
        rows = db.execute("SELECT details FROM outfits ORDER BY updated DESC").fetchall()
    return [{**d, **_ref_access_fields(d)} for d in (json.loads(row[0]) for row in rows)
            if _ref_item_visible(d)
            and (_adult_access() or not _costume_text_adult(d.get("label"), d.get("notes"), d.get("tags")))]


@app.post("/api/ref_costumes/outfits")
def api_save_costume_outfit():
    try:
        data = json.loads(request.form.get("details", ""))
        if not isinstance(data, dict):
            raise ValueError
        outfit_id = data.get("id", "")
        label, notes = data["label"].strip(), data.get("notes", "").strip()
        tags, items = data.get("tags", []), data["items"]
        if not isinstance(outfit_id, str) or (outfit_id and not re.fullmatch(r"[a-f0-9]{24}", outfit_id)):
            raise ValueError
        if not label or len(label) > 80 or len(notes) > 200:
            raise ValueError
        if not isinstance(tags, list) or len(tags) > 8 or any(not isinstance(tag, str) or not tag.strip() or len(tag) > 20 for tag in tags):
            raise ValueError
        if not isinstance(items, list) or not 1 <= len(items) <= 8:
            raise ValueError
        if any(not isinstance(item, str) or not re.fullmatch(r"(builtin-\d{1,4}|[a-f0-9]{24})", item) for item in items):
            raise ValueError
        if len(set(items)) != len(items):
            raise ValueError
    except (KeyError, ValueError, AttributeError, TypeError):
        return jsonify({"error": "套装名称、标签或单品格式不正确"}), 400

    upload = request.files.get("preview")
    if upload is None:
        return jsonify({"error": "缺少套装拼图"}), 400
    try:
        from PIL import Image
        raw = upload.stream.read(4 * 1024 * 1024 + 1)
        if len(raw) > 4 * 1024 * 1024:
            raise ValueError
        with Image.open(io.BytesIO(raw)) as photo:
            if photo.format not in {"PNG", "WEBP"} or not all(1 <= size <= 1600 for size in photo.size):
                raise ValueError
            preview = io.BytesIO()
            photo.convert("RGB").save(preview, "WEBP", quality=92)
    except (ValueError, OSError, Image.DecompressionBombError):
        return jsonify({"error": "套装拼图格式或尺寸不正确"}), 400

    details = {
        "id": outfit_id or uuid.uuid4().hex[:24], "label": label, "notes": notes,
        "tags": list(dict.fromkeys(tag.strip() for tag in tags)), "items": items,
        "owner_id": g.user["id"], "visibility": "private",
    }
    COSTUME_OUTFIT_DB.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(COSTUME_OUTFIT_DB) as db:
        _ensure_costume_outfit_schema(db)
        if outfit_id:
            old = db.execute("SELECT details FROM outfits WHERE id=?", (outfit_id,)).fetchone()
            if old:
                old_details = json.loads(old[0])
                if not _ref_item_editable(old_details):
                    abort(403)
                details = {**old_details, **details}
        values = (json.dumps(details, ensure_ascii=False), preview.getvalue(), time.time(), details["id"])
        if outfit_id:
            updated = db.execute("UPDATE outfits SET details = ?, preview = ?, updated = ? WHERE id = ?", values)
            if not updated.rowcount:
                abort(404)
        else:
            db.execute("INSERT INTO outfits (details, preview, updated, id) VALUES (?, ?, ?, ?)", values)
    return jsonify(details)


@app.get("/api/ref_costume_outfit_img/<name>")
def api_costume_outfit_img(name: str):
    if not re.fullmatch(r"[a-f0-9]{24}\.webp", name) or not COSTUME_OUTFIT_DB.is_file():
        abort(404)
    with sqlite3.connect(COSTUME_OUTFIT_DB) as db:
        _ensure_costume_outfit_schema(db)
        row = db.execute("SELECT preview FROM outfits WHERE id = ?", (Path(name).stem,)).fetchone()
    if row is None:
        abort(404)
    with sqlite3.connect(COSTUME_OUTFIT_DB) as db:
        details_row = db.execute("SELECT details FROM outfits WHERE id=?", (Path(name).stem,)).fetchone()
    if not details_row:
        abort(404)
    details = json.loads(details_row[0])
    if not _ref_item_visible(details):
        abort(404)
    if not _adult_access() and _costume_text_adult(details.get("label"), details.get("notes"), details.get("tags")):
        abort(404)
    response = send_file(io.BytesIO(row[0]), mimetype="image/webp")
    response.cache_control.no_store = True
    return response


def _read_costume_metadata() -> dict:
    try:
        data = json.loads(COSTUME_META_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}


@app.post("/api/ref_costumes/attributes")
def api_ref_costume_attributes():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "服装标注格式不正确"}), 400
    key, attributes = data.get("id"), data.get("attributes")
    fields = {"color", "style", "material", "season"}
    if (not isinstance(key, str) or not re.fullmatch(r"(builtin-\d{1,4}|[a-f0-9]{24})", key)
            or not isinstance(attributes, dict) or set(attributes) != fields):
        return jsonify({"error": "服装标注格式不正确"}), 400
    clean = {}
    for field, values in attributes.items():
        if (not isinstance(values, list) or len(values) > 8
                or any(not isinstance(value, str) or not value.strip() or len(value.strip()) > 20
                       for value in values)):
            return jsonify({"error": "每项标注最多 8 个标签，每个标签最多 20 字"}), 400
        clean[field] = list(dict.fromkeys(value.strip() for value in values if value.strip() != "未标注"))
    try:
        with COSTUME_META_LOCK:
            metadata = _read_costume_metadata()
            old = metadata.get(key, {})
            access = old
            if not key.startswith("builtin-") and not (REF_COSTUME_DIR / (key + ".webp")).is_file():
                if not COSTUME_OUTFIT_DB.is_file():
                    return jsonify({"error": "服装不存在"}), 404
                with sqlite3.connect(COSTUME_OUTFIT_DB) as db:
                    row = db.execute("SELECT details FROM outfits WHERE id=?", (key,)).fetchone()
                if not row:
                    return jsonify({"error": "服装不存在"}), 404
                access = json.loads(row[0])
            if ((key.startswith("builtin-") and g.user.get("role") != "admin")
                    or not _ref_item_editable(access)):
                return jsonify({"error": "无权修改该服装的标注"}), 403
            details = {**old, "attributes": clean,
                       "owner_id": access.get("owner_id"),
                       "visibility": access.get("visibility", "public")}
            metadata[key] = details
            REF_COSTUME_DIR.mkdir(parents=True, exist_ok=True)
            pending = COSTUME_META_FILE.with_suffix(".tmp")
            pending.write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
            pending.replace(COSTUME_META_FILE)
    except (OSError, ValueError, sqlite3.Error):
        return jsonify({"error": "服装标注保存失败"}), 500
    return jsonify({**details, **_ref_access_fields(details)})


@app.post("/api/ref_costumes/metadata")
def api_ref_costume_metadata():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "服装信息格式不正确"}), 400
    key, label, prompt = (data.get(field) for field in ("id", "label", "prompt"))
    if not all(isinstance(value, str) for value in (key, label, prompt)):
        return jsonify({"error": "服装信息格式不正确"}), 400
    if not re.fullmatch(r"(builtin-\d{1,4}|[a-f0-9]{24})", key):
        return jsonify({"error": "服装编号不正确"}), 400
    if not key.startswith("builtin-") and not (REF_COSTUME_DIR / (key + ".webp")).is_file():
        return jsonify({"error": "服装已不存在"}), 404
    if key.startswith("builtin-") and g.user.get("role") != "admin":
        return jsonify({"error": "公共服装仅管理员可修改"}), 403
    label, prompt = label.strip(), prompt.strip()
    if not label or len(label) > 80 or len(prompt) > 600:
        return jsonify({"error": "请填写服装名称，提示词最多 600 字"}), 400
    try:
        with COSTUME_META_LOCK:
            metadata = _read_costume_metadata()
            old = metadata.get(key, {})
            if not old and g.user.get("role") != "admin":
                return jsonify({"error": "无权修改该服装"}), 403
            if old and not _ref_item_editable(old):
                return jsonify({"error": "无权修改该服装"}), 403
            details = {**old, "label": label, "prompt": prompt}
            if not old:
                details["owner_id"] = None if key.startswith("builtin-") else g.user["id"]
                details["visibility"] = "public" if key.startswith("builtin-") else "private"
            metadata[key] = details
            REF_COSTUME_DIR.mkdir(parents=True, exist_ok=True)
            pending = COSTUME_META_FILE.with_suffix(".tmp")
            pending.write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
            pending.replace(COSTUME_META_FILE)
    except (OSError, ValueError):
        return jsonify({"error": "服装信息保存失败"}), 500
    return jsonify(details)


@app.get("/api/ref_costume_img/<name>")
def api_ref_costume_img(name: str):
    if not re.fullmatch(r"[a-f0-9]{24}\.webp", name):
        abort(404)
    meta = _read_costume_metadata().get(Path(name).stem, {})
    if not _ref_item_visible(meta):
        abort(404)
    if not _adult_access() and _costume_text_adult(meta.get("label"), meta.get("prompt")):
        abort(404)
    return send_from_directory(REF_COSTUME_DIR, name, mimetype="image/webp")


@app.post("/api/library/upload")
def api_library_upload():
    quota_err = _check_storage_quota(g.user)
    if quota_err:
        return quota_err
    kind = request.form.get("type", "")
    up = request.files.get("file")
    if not up or not up.filename:
        return jsonify({"error": "缺少图片"}), 400
    suffix = Path(up.filename).suffix.lower()
    if suffix not in (".png", ".jpg", ".jpeg", ".webp"):
        return jsonify({"error": "不支持的图片格式"}), 400
    stamp = int(time.time())
    uid = uuid.uuid4().hex[:6]
    try:
        from PIL import Image
        if kind == "costume":
            buf = io.BytesIO()
            with Image.open(up.stream) as im:
                photo = ImageOps.exif_transpose(im).convert("RGB")
                photo.thumbnail((1600, 1600))
                photo.save(buf, "WEBP", quality=92)
            content = buf.getvalue()
            name = hashlib.sha256(content).hexdigest()[:24] + ".webp"
            REF_COSTUME_DIR.mkdir(parents=True, exist_ok=True)
            target = REF_COSTUME_DIR / name
            if not target.exists():
                with tempfile.NamedTemporaryFile(dir=REF_COSTUME_DIR, delete=False) as pending:
                    temporary = Path(pending.name)
                    try:
                        pending.write(content)
                        pending.close()
                        temporary.replace(target)
                    finally:
                        temporary.unlink(missing_ok=True)
            with COSTUME_META_LOCK:
                metadata = _read_costume_metadata()
                metadata[Path(name).stem] = {
                    "label": f"个人服装 · {name[:6]}", "prompt": "",
                    "owner_id": g.user["id"], "visibility": "private",
                }
                pending = COSTUME_META_FILE.with_suffix(".tmp")
                pending.write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
                pending.replace(COSTUME_META_FILE)
            return jsonify({"ok": True, "name": name, "label": f"个人服装 · {name[:6]}"})
        if kind == "avatar":
            REF_PORTRAIT_DIR.mkdir(parents=True, exist_ok=True)
            name = f"user_{stamp}_{uid}.webp"
            with Image.open(up.stream) as im:
                im.convert("RGB").save(REF_PORTRAIT_DIR / name, "WEBP", quality=92)
            _update_portrait_meta(Path(name).stem, {
                "标题": f"个人补充 {stamp}", "分区": "个人补充",
                "发长": "未标注", "发型名称": "",
                "owner_id": g.user["id"], "visibility": "private",
            })
            return jsonify({"ok": True, "name": name})
        if kind == "pose":
            REF_POSE_DIR.mkdir(parents=True, exist_ok=True)
            REF_POSE_THUMB_DIR.mkdir(parents=True, exist_ok=True)
            name = f"user_{stamp}_{uid}.png"
            _update_pose_meta(Path(name).stem, {
                "owner_id": g.user["id"], "visibility": "private",
                "分类": "个人补充",
            })
            with Image.open(up.stream) as im:
                im = im.convert("RGB")
                im.save(REF_POSE_DIR / name, "PNG")
                thumb = im.copy()
                thumb.thumbnail((160, 160))
                thumb.save(REF_POSE_THUMB_DIR / f"{Path(name).stem}.webp", "WEBP", quality=80)
            return jsonify({"ok": True, "name": name})
    except Exception:  # noqa: BLE001
        return jsonify({"error": "写入素材库失败"}), 500
    return jsonify({"error": "未知类型"}), 400


@app.post("/api/jobs")
def api_create():
    if g.user.get("status") != "active":
        if g.user.get("status") == "pending":
            return jsonify({"error": "账号尚未开通，请先在个人设置验证邮箱（验证后自动开通并赠送 10 积分），或使用兑换码激活"}), 403
        return jsonify({"error": "账号已被封禁"}), 403
    if int(g.user.get("credits") or 0) <= 0:
        return jsonify({"error": "积分不足"}), 402
    quota_err = _check_storage_quota(g.user)
    if quota_err:
        return quota_err
    # 排队配额前置检查：已满额就直接拒，不必等走到后面才报错，也不该白做后续工作
    with JOBS_LOCK:
        mine = [(j.get("queue_order") or 0, len(j.get("items") or [])) for j in JOBS.values()
                if j.get("owner_id") == g.user.get("id") and j["status"] == "queued"]
    my_queued = len(mine)
    my_queued_items = sum(n for _, n in mine)
    last_order = max((o for o, _ in mine), default=0)
    if my_queued >= MAX_QUEUED_PER_USER:
        return jsonify({
            "error": f"你已有 {my_queued} 个任务在排队（上限 {MAX_QUEUED_PER_USER}）。"
                     f"等前面的跑完再提交吧。"
        }), 429
    instance_id = request.form.get("instance_id", "").strip()
    route = request.form.get("route", "t2i")
    prompt_text = request.form.get("prompt_text", "")
    pose = request.form.get("pose") or None
    if pose and "/" in pose:
        # 兼容路径式键；保留 repo/category/pose 三段结构（VNCCS 重名姿势需要全键）
        pose = "/".join(
            re.sub(r"[^a-z0-9]+", "_", seg.lower()).strip("_")
            for seg in pose.split("/") if seg.strip()
        )
    seed_mode = request.form.get("seed_mode", "random")
    stop_after = request.form.get("stop_after", "true") == "true"
    platform = request.form.get("platform", "vast").strip() or "vast"
    if platform not in ("vast", "autodl"):
        return jsonify({"error": "未知平台"}), 400

    seed = None
    if seed_mode == "fixed":
        try:
            seed = int(request.form.get("seed", ""))
        except ValueError:
            return jsonify({"error": "固定 seed 需要数字"}), 400

    if platform == "autodl":
        if route not in AUTODL_ROUTES:
            return jsonify({"error": "当前后端暂不支持姿势迁移/姿势库路线"}), 400
        cfg = autodl_config()
        host = request.form.get("autodl_host", "").strip() or cfg["host"]
        port_raw = request.form.get("autodl_port", "").strip()
        try:
            port = int(port_raw) if port_raw else cfg["port"]
        except ValueError:
            return jsonify({"error": "后端端口需要数字"}), 400
        if not (0 < port < 65536):
            return jsonify({"error": "后端端口不合法"}), 400
        if (host, port) != (cfg["host"], cfg["port"]):
            autodl_save(host, port)
        instance_id = f"{host}:{port}"
        try:
            rc, out, err = _ssh(host, port, "echo ok", timeout=30)
        except subprocess.TimeoutExpired:
            return jsonify({
                "error": f"后端连接超时（{host}:{port}）：实例可能正在跑其他任务或网络不稳，请稍后重试"
            }), 504
        except Exception as exc:  # noqa: BLE001
            return jsonify({"error": f"后端连接失败（{host}:{port}）：{str(exc)[:150]}"}), 502
        if rc != 0 or "ok" not in out:
            return jsonify({
                "error": f"后端连接失败（{host}:{port}）："
                         "请确认实例已开机、端口正确、公钥已写入实例"
            }), 400
    else:
        try:
            info = instance_info(instance_id)
        except Exception as exc:  # noqa: BLE001
            return jsonify({"error": f"实例不存在或查询失败: {str(exc)[:150]}"}), 400
        if info["status"] != "running":
            return jsonify({"error": f"实例未运行（当前 {info['status']}），请先启动"}), 400

    params: dict = {}
    if route in ("t2i", "edit"):
        params, perr = _job_params(request.form)
        if perr:
            return jsonify({"error": perr}), 400

    job_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    saved: list[str] = []
    folder = TMP_DIR / job_id
    folder.mkdir(parents=True, exist_ok=True)
    for n, up in enumerate(request.files.getlist("images")):
        suffix = Path(up.filename or "x.png").suffix.lower()
        if suffix not in (".png", ".jpg", ".jpeg", ".webp"):
            return jsonify({"error": f"不支持的图片格式 {suffix}"}), 400
        dest = folder / f"img_{n:02d}{suffix}"
        up.save(dest)
        saved.append(str(dest))

    try:
        items = plan_items(route, saved, prompt_text, pose)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    post_content = (request.form.get("post_content") or "").strip()[:300]
    if route == "pose" and post_content:
        content = POSE_CONTENT_PRESETS.get(post_content, post_content)
        for it in items:
            it["post_content"] = content
    if len(items) > MAX_ITEMS:
        return jsonify({"error": f"单次最多 {MAX_ITEMS} 张"}), 400

    # 真正的公平约束：排队总张数。单卡张数不够 —— 10 个任务×10 张 = 100 张。
    # 放在单次上限之前：这个原因更贴近“为什么现在不能交”，优先告知。
    if my_queued_items + len(items) > MAX_QUEUED_ITEMS_PER_USER:
        return jsonify({
            "error": f"排队中的图一共最多 {MAX_QUEUED_ITEMS_PER_USER} 张。"
                     f"你现在已排 {my_queued_items} 张，本次 {len(items)} 张会超上限，"
                     f"等前面的跑完再提交吧。"
        }), 429

    # 公平性限制：一个 job 内是串行的，批量太大就相当于把后端包了
    if len(items) > MAX_ITEMS_PER_JOB:
        return jsonify({
            "error": f"单次最多 {MAX_ITEMS_PER_JOB} 张（本次 {len(items)} 张）。"
                     f"需要更多请分几次提交，避免长时间占用后端。"
        }), 400

    job = {
        "id": job_id,
        "owner_id": g.user["id"],
        "instance": instance_id,
        "platform": platform,
        "route": route,
        "params": params,
        "post_content": post_content,
        "seed_mode": seed_mode,
        "seed": seed,
        "stop_after": stop_after,
        "status": "queued",
        "error": None,
        "total": len(items),
        "done": 0,
        "failed": 0,
        "created": datetime.now().isoformat(timespec="seconds"),
        "items": [dict(it, status="pending") for it in items],
    }
    payment_error = _enqueue_with_credits(job)
    if payment_error:
        return payment_error
    return jsonify({"job_id": job_id, "total": len(items)})


def _job_for_user(job_id: str) -> dict:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if job is None or not can_access_job(g.user, job):
        abort(404)
    return job


@app.get("/api/jobs/<job_id>")
def api_job(job_id: str):
    return jsonify(_public(_job_for_user(job_id)))


@app.post("/api/jobs/<job_id>/cancel")
def api_cancel(job_id: str):
    queued_only = request.args.get("queued_only") == "1"
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is None or not can_access_job(g.user, job):
            return jsonify({"error": "任务不存在"}), 404
        if job["status"] in ("done", "failed"):
            return jsonify({"error": "任务已结束"}), 400
        if queued_only and job["status"] != "queued":
            return jsonify({"error": "任务已离开等待队列"}), 409
        worker = GENERATION_WORKERS.get(job_id)
        if worker is None:
            job["cancel"] = True
            if job["status"] == "queued":
                job["status"] = "canceled"
                job["error"] = "已取消"
    if worker:
        host, port, comfy_dir = worker
        capability = shlex.quote("prompt_id = json_data.get('prompt_id')")
        server_source = shlex.quote(f"{comfy_dir}/server.py")
        directory = shlex.quote(f"/root/jobs/{job_id}")
        marker = shlex.quote(f"/root/jobs/{job_id}/.cancel")
        try:
            rc, _, _ = _ssh(host, port, f"grep -Fq -- {capability} {server_source} || exit 42; "
                                       f"mkdir -p -- {directory} && touch -- {marker}", timeout=18)
            if rc == 42:
                return jsonify({"error": "当前生成服务不支持按任务停止运行中的生成"}), 409
            if rc:
                return jsonify({"error": "暂时无法联系生成服务，请重试取消"}), 503
        except (OSError, subprocess.TimeoutExpired):
            return jsonify({"error": "暂时无法联系生成服务，请重试取消"}), 503
        with JOBS_LOCK:
            if job["status"] in ("done", "failed"):
                return jsonify({"error": "任务已结束"}), 400
            job["cancel"] = True
    _save_jobs()
    return jsonify({"ok": True, "status": job["status"]})


@app.post("/api/jobs/<job_id>/move")
def api_move_generation(job_id: str):
    body = request.get_json(silent=True) or {}
    direction = body.get("direction") if isinstance(body, dict) else None
    if direction not in ("up", "down"):
        return jsonify({"error": "请选择上移或下移"}), 400
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job or not can_access_job(g.user, job):
            return jsonify({"error": "任务不存在"}), 404
        if job["status"] != "queued":
            return jsonify({"error": "只能移动等待中的任务"}), 409
        queued = _queued_generations(_generation_key(job))
        if g.user.get("role") != "admin":
            queued = [entry for entry in queued if entry.get("owner_id") == g.user.get("id")]
        index = queued.index(job) + (-1 if direction == "up" else 1)
        if index < 0 or index >= len(queued):
            return jsonify({"jobs": [_generation_position(job)]})
        neighbor = queued[index]
        job["queue_order"], neighbor["queue_order"] = neighbor["queue_order"], job["queue_order"]
        for entry in (job, neighbor):
            entry["queue_revision"] += 1
        _save_jobs()
        return jsonify({"jobs": [_generation_position(job), _generation_position(neighbor)]})


@app.get("/api/jobs/<job_id>/input_file/<role>")
def api_job_input_file(job_id: str, role: str):
    if role not in ("identity", "pose", "target", "source", "end_image", "outfit_ref", "edit_outfit_1", "edit_outfit_2"):
        abort(404)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", job_id):
        abort(404)
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job or not can_access_job(g.user, job):
            abort(404)
        name = (job.get("meta") or {}).get(role)
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+\.(png|webp|jpg|jpeg)", name, re.I):
        abort(404)
    folders = [TMP_DIR / job_id]
    if role == "identity":
        folders.append(REF_PORTRAIT_DIR)
    elif role == "pose":
        folders.append(REF_POSE_DIR)
    for folder in folders:
        path = folder / name
        if path.resolve().parent != folder.resolve() or not path.is_file():
            continue
        return send_file(path, max_age=0)
    abort(404)


@app.get("/api/jobs/<job_id>/input_thumb/<role>")
def api_job_input_thumb(job_id: str, role: str):
    if role not in ("identity", "pose", "target", "source", "end_image", "outfit_ref", "edit_outfit_1", "edit_outfit_2"):
        abort(404)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", job_id):
        abort(404)
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job or not can_access_job(g.user, job):
            abort(404)
        name = (job.get("meta") or {}).get(role)
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+\.(png|webp|jpg|jpeg)", name, re.I):
        abort(404)
    folders = [TMP_DIR / job_id]
    if role == "identity":
        folders.append(REF_PORTRAIT_DIR)
    elif role == "pose":
        folders.append(REF_POSE_DIR)
    if Image is None:
        abort(503)
    for folder in folders:
        path = folder / name
        if path.resolve().parent != folder.resolve() or not path.is_file():
            continue
        try:
            with Image.open(path) as image:
                thumbnail = ImageOps.exif_transpose(image)
                thumbnail.thumbnail((112, 112))
                content = io.BytesIO()
                thumbnail.convert("RGB").save(content, "WEBP", quality=76)
            content.seek(0)
            return send_file(content, mimetype="image/webp", max_age=0)
        except (OSError, ValueError):
            continue
    abort(404)


_OUT_THUMB_LOCK = threading.Lock()


@app.get("/api/out_thumb")
def api_out_thumb():
    file = str(request.args.get("file") or "")
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+\.(png|webp|jpg|jpeg|webm|mp4)", file):
        abort(400)
    job_id = file.split("/", 1)[0]
    with JOBS_LOCK:
        job = _job_for_output(job_id, file)
    if not job or not can_access_job(g.user, job):
        abort(404)
    src = OUT_DIR / file
    if not src.is_file():
        abort(404)
    still_image = src.suffix.lower() in STILL_IMAGE_FORMATS
    cache_key = f"{WATERMARK_VERSION}:{file}" if still_image else file
    cache = OUT_THUMB_DIR / (hashlib.sha1(cache_key.encode()).hexdigest() + ".webp")
    try:
        if not cache.is_file() or cache.stat().st_mtime < src.stat().st_mtime:
            with _OUT_THUMB_LOCK:
                if not cache.is_file() or cache.stat().st_mtime < src.stat().st_mtime:
                    if Image is None:
                        abort(500)
                    OUT_THUMB_DIR.mkdir(parents=True, exist_ok=True)
                    if still_image:
                        with Image.open(src) as original:
                            im = ImageOps.exif_transpose(original)
                        im.thumbnail((320, 320), Image.Resampling.LANCZOS)
                        im = add_watermark(im, thumbnail=True)
                    else:
                        import imageio_ffmpeg
                        with contextlib.closing(imageio_ffmpeg.read_frames(str(src), pix_fmt="rgb24")) as gen:
                            meta = next(gen)
                            frame = next(gen)
                        im = Image.frombytes("RGB", meta["size"], frame)
                        im.thumbnail((320, 320))
                    with tempfile.NamedTemporaryFile(dir=OUT_THUMB_DIR, suffix=".webp", delete=False) as pending:
                        tmp = Path(pending.name)
                    try:
                        im.save(tmp, "WEBP", quality=85 if still_image else 75)
                        tmp.replace(cache)
                    finally:
                        tmp.unlink(missing_ok=True)
    except FileNotFoundError:
        abort(404)
    except (OSError, RuntimeError, ValueError, StopIteration):
        abort(500)
    response = send_from_directory(OUT_THUMB_DIR, cache.name, mimetype="image/webp", max_age=86400)
    response.headers["Cache-Control"] = "private, max-age=86400"
    return response


@app.get("/api/jobs")
def api_jobs():
    raw_limit = request.args.get("limit", "").strip()
    limit = 0
    if raw_limit:
        try:
            limit = max(0, min(int(raw_limit), 5000))
        except ValueError:
            limit = 0
    with JOBS_LOCK:
        jobs = [job for job in JOBS.values() if can_access_job(g.user, job)]
        if request.args.get("active") == "1":
            jobs = [job for job in jobs if job["status"] in ("queued", "running")]
        # 用 .get：一条缺 created 的存量任务不能把整个列表打成 500。
        # （实测过：脏数据导致所有人的历史记录都打不开）
        ordered = sorted(jobs, key=lambda x: x.get("created") or "", reverse=True)
        if limit > 0:
            ordered = ordered[:limit]
        return jsonify([_public(j) for j in ordered])


@app.post("/api/history/delete")
def api_history_delete():
    data = request.get_json(silent=True) or {}
    job_id = str(data.get("job_id") or "")
    file = str(data.get("file") or "")
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+\.(png|webp|jpg|jpeg|webm|mp4)", file):
        return jsonify({"error": "文件路径不合法"}), 400
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is None or not can_access_job(g.user, job):
            return jsonify({"error": "任务不存在"}), 404
        if job.get("nowpay_image") and not job.get("nowpay_settled"):
            return jsonify({"error": "生图次数仍在结算，请稍后删除"}), 409
        # 能看不等于能删：管理员能看到所有人的图，但删除是不可逆的（unlink）。
        # 如果不是自己的，必须显式带 confirm_other=true，
        # 否则在混在一起的历史里很容易误删别人的作品。
        is_other = job.get("owner_id") != g.user.get("id")
        if is_other and g.user.get("role") != "admin":
            return jsonify({"error": "任务不存在"}), 404
        if is_other and not bool(data.get("confirm_other")):
            return jsonify({
                "error": "这是其他用户的作品，删除不可恢复",
                "owner": _owner_label(job.get("owner_id")),
                "needs_confirm": True,
            }), 409
        items = job.get("items") or []
        target = next((it for it in items if it.get("file") == file), None)
        if target is None:
            return jsonify({"error": "记录不存在"}), 404
        path = OUT_DIR / file
        try:
            if path.is_file():
                path.unlink()
        except OSError:
            return jsonify({"error": "删除文件失败"}), 500
        items.remove(target)
        job["items"] = items
        job["total"] = len(items)
        job["done"] = sum(1 for it in items if it.get("status") == "done")
        job["failed"] = sum(1 for it in items if it.get("status") == "failed")
        if not items:
            JOBS.pop(job_id, None)
            job_dir = OUT_DIR / job_id
            try:
                if job_dir.is_dir() and not any(job_dir.iterdir()):
                    job_dir.rmdir()
            except OSError:
                pass
        _save_jobs()
    _invalidate_storage_cache(job.get("owner_id"))
    if is_other:
        # 删别人的东西必须留痕：事后能查到是谁删的
        USER_STORE.audit(g.user, "history.delete_other", str(job.get("owner_id") or ""),
                         "job=%s file=%s owner=%s" % (job_id, file, _owner_label(job.get("owner_id"))),
                         client_ip())
    return jsonify({"ok": True})


def _purge_meta_file(path: Path, owned) -> int:
    """把一个 JSON 元数据文件里属于某人的条目删掉，返回删了几条。

    两种格式都存在：头像/姿势是 list，服装/提示词是 dict（键是文件名）。
    先写临时文件再 replace —— 中途崩了也不会留下半个 JSON 把素材库打挂。
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return 0
    if isinstance(raw, list):
        kept = [it for it in raw if not (isinstance(it, dict) and owned(it))]
        removed = len(raw) - len(kept)
        out = kept
    elif isinstance(raw, dict):
        out = {k: v for k, v in raw.items() if not (isinstance(v, dict) and owned(v))}
        removed = len(raw) - len(out)
    else:
        return 0
    if not removed:
        return 0
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        return 0
    return removed


def purge_user_content(owner_id: int) -> dict:
    """删除某人名下的全部内容：任务记录、输出文件、素材、提示词。

    只在「删账号」时调用，调用方必须先拿到明确确认（打一遍邮箱）。
    匹配条件永远是 owner_id 完全相等 —— owner_id 为空的是内置素材，
    别人的东西一张都不碰。

    有任务在排队或生成时抛 RuntimeError 拒绝：worker 还在往那个目录写文件，
    现在删只会留下一半残骸，而且 JOBS 里马上又会冒出新记录。
    """
    uid = int(owner_id)
    stats = {"jobs": 0, "files": 0, "bytes": 0, "materials": 0, "prompts": 0}

    with JOBS_LOCK:
        mine = [job for job in JOBS.values() if job.get("owner_id") == uid]
        busy = [job for job in mine if job.get("status") in ("queued", "running")
                or (job.get("nowpay_image") and not job.get("nowpay_settled"))]
        if busy:
            raise RuntimeError("该账号还有 %d 个任务在排队或生成，等它结束再删" % len(busy))
        for job in mine:
            for it in job.get("items") or []:
                rel = str(it.get("file") or "")
                if not re.fullmatch(r"[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+\.(png|webp|jpg|jpeg|webm|mp4)", rel):
                    continue
                path = OUT_DIR / rel
                try:
                    if path.is_file():
                        stats["bytes"] += path.stat().st_size
                        path.unlink()
                        stats["files"] += 1
                except OSError:
                    pass
            job_id = str(job.get("id") or "")
            if job_id:
                JOBS.pop(job_id, None)
                stats["jobs"] += 1
                try:
                    job_dir = OUT_DIR / job_id
                    if job_dir.is_dir() and not any(job_dir.iterdir()):
                        job_dir.rmdir()
                except OSError:
                    pass
        if stats["jobs"]:
            _save_jobs()

    # 素材：头像 / 姿势 / 服装。先按元数据找出他名下的条目，再删文件、删条目。
    portrait_stems = [s for s, m in (_portrait_meta() or {}).items()
                      if isinstance(m, dict) and m.get("owner_id") == uid]
    for stem in portrait_stems:
        for ext in (".webp", ".png", ".jpg", ".jpeg"):
            f = REF_PORTRAIT_DIR / (stem + ext)
            try:
                if f.is_file():
                    stats["bytes"] += f.stat().st_size
                    f.unlink()
            except OSError:
                pass
        stats["materials"] += 1
    if portrait_stems:
        _purge_meta_file(PORTRAIT_META_FILE, lambda it: it.get("owner_id") == uid)
        _PORTRAIT_META_CACHE["mtime"] = 0.0

    pose_stems = [s for s, m in (_pose_meta() or {}).items()
                  if isinstance(m, dict) and m.get("owner_id") == uid]
    for stem in pose_stems:
        for ext in (".png", ".webp", ".jpg", ".jpeg"):
            f = REF_POSE_DIR / (stem + ext)
            try:
                if f.is_file():
                    stats["bytes"] += f.stat().st_size
                    f.unlink()
            except OSError:
                pass
        stats["materials"] += 1
    if pose_stems:
        _purge_meta_file(POSE_META_FILE, lambda it: it.get("owner_id") == uid)
        _POSE_META_CACHE["mtime"] = 0.0

    try:
        with COSTUME_META_LOCK:
            owned = [k for k, v in _read_costume_metadata().items()
                     if isinstance(v, dict) and v.get("owner_id") == uid]
            for key in owned:
                f = REF_COSTUME_DIR / (key + ".webp")
                try:
                    if f.is_file():
                        stats["bytes"] += f.stat().st_size
                        f.unlink()
                except OSError:
                    pass
                stats["materials"] += 1
            if owned:
                _purge_meta_file(COSTUME_META_FILE, lambda it: it.get("owner_id") == uid)
    except Exception:  # noqa: BLE001
        pass

    # 提示词库：正文是 .txt，示例图是 examples/<stem>.webp
    try:
        with PROMPT_META_LOCK:
            names = [n for n, m in _read_prompt_meta().items()
                     if isinstance(m, dict) and m.get("owner_id") == uid]
            for name in names:
                if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.txt", name):
                    continue
                f = PROMPT_DIR / name
                try:
                    if f.is_file():
                        stats["bytes"] += f.stat().st_size
                        f.unlink()
                except OSError:
                    pass
                try:
                    (PROMPT_EXAMPLE_DIR / (Path(name).stem + ".webp")).unlink(missing_ok=True)
                except OSError:
                    pass
                stats["prompts"] += 1
            if names:
                _purge_meta_file(PROMPT_META_FILE, lambda it: it.get("owner_id") == uid)
    except Exception:  # noqa: BLE001
        pass

    _invalidate_storage_cache(uid)
    return stats


app.extensions["purge_user_content"] = purge_user_content


def mark_timing(job: dict | None, name: str, seconds: float) -> None:
    """把一次操作的耗时记进 job["timings"]["marks"]。

    为什么记：38 秒的任务里真正算图只有 7 秒，剩下全是 SSH 往返、轮询粒度、
    转码和 scp。没有分段数字就只能凭感觉优化，容易改错地方。
    """
    if job is None:
        return
    try:
        job.setdefault("timings", {}).setdefault("marks", {})[name] = round(float(seconds), 2)
    except Exception:  # noqa: BLE001
        pass


def _timing_stats(vals: list[float]) -> dict:
    vals = sorted(vals)
    if not vals:
        return {"count": 0}
    n = len(vals)

    def pct(p: float) -> float:
        return vals[min(n - 1, int(round((n - 1) * p)))]

    return {"count": n, "avg": round(sum(vals) / n, 1), "median": round(pct(0.5), 1),
            "p90": round(pct(0.9), 1), "min": round(vals[0], 1), "max": round(vals[-1], 1)}


# ---------- 生成耗时预估 ----------
# 样本少的时候不给数：37 条历史记录里同一配置最快 23 秒、最慢 113 秒，
# 4 倍差距，过早给「预计 30 秒」只会失信。所以设最小样本数，并只给区间。
ETA_MIN_SAMPLES = 3
ETA_WINDOW = 8              # 每个桶只取最近 N 次：历史里混着两个性能档位
ETA_OUTLIER_FACTOR = 2.5    # 比最近 3 次的中位数慢超过 2.5 倍 = 旧档位/异常，剔掉
ETA_CACHE_TTL = 60          # 秒；jobs 每秒都在轮询，不必每次重读文件
_ETA_CACHE: dict = {"stamp": None, "at": 0.0, "buckets": {}}


def _eta_key(route: str | None, steps) -> str:
    return f"{route or '?'}|{steps if steps is not None else '?'}"


def _eta_buckets() -> dict[str, list[float]]:
    """按 (路线, 步数) 汇总最近的端到端耗时。

    两个坑：
    1. 只用「真的出了图」的记录。timings.log 里有 10 条 done=0、items_done={}
       的脏记录（total 却是 45.8 秒），和失败任务的「中断时刻」一样不能用。
    2. 只取最近 ETA_WINDOW 次。total 含取图耗时，而 WebP 改动（commit f5d3656）
       把取图从约 70 秒压到 1–3 秒，历史里因此并存 96 秒和 25 秒两个档位；
       全量平均会给出一个谁都不符合的数字。
    """
    try:
        st = TIMINGS_FILE.stat()
    except OSError:
        return {}
    stamp = (st.st_mtime, st.st_size)
    if _ETA_CACHE["stamp"] == stamp and time.time() - _ETA_CACHE["at"] < ETA_CACHE_TTL:
        return {k: list(v[-ETA_WINDOW:]) for k, v in _ETA_CACHE["buckets"].items()}   # 命中缓存也要截窗口
    buckets: dict[str, list[float]] = {}
    try:
        lines = TIMINGS_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for line in lines:
        try:
            rec = json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        total = rec.get("total")
        if not isinstance(total, (int, float)) or total <= 0 or rec.get("failed"):
            continue
        per_item = rec.get("items_done")
        if not isinstance(per_item, dict) or not any(
                isinstance(v, (int, float)) and v > 0 for v in per_item.values()):
            continue        # 没算出任何一张图，耗时无从参考
        buckets.setdefault(_eta_key(rec.get("route"), rec.get("steps")), []).append(float(total))
    _ETA_CACHE.update(stamp=stamp, at=time.time(), buckets=buckets)
    return {k: list(v[-ETA_WINDOW:]) for k, v in buckets.items()}


def _recent_samples(vals: list[float]) -> list[float]:
    """取最近样本并剔掉旧性能档位。

    历史里并存两个档位：WebP 改动前 total 约 96–155 秒（取图要 70 秒），
    改动后 25–37 秒。只靠“取最近 N 次”不够——N 稍大就会把旧档位拉回来。
    所以用双向相对准则：与“最近 3 次的中位数”相差超过 ETA_OUTLIER_FACTOR 倍的，
    判定为另一个档位或异常。偏高会高估，偏低会低估，两边都得剔。
    若整机真的变慢，最近 3 次也会跟着变慢，基准随之上移，不会误删新数据。
    """
    vals = vals[-ETA_WINDOW:]
    if not vals:
        return []
    tail = sorted(vals[-3:])
    ref = tail[len(tail) // 2]
    lo, hi = ref / ETA_OUTLIER_FACTOR, ref * ETA_OUTLIER_FACTOR
    return [v for v in vals if lo <= v <= hi]


def _eta_estimate(job: dict) -> dict | None:
    """预计总耗时区间；样本不足或任务不在跑时返回 None，前端就不显示。"""
    if job.get("status") != "running":
        return None
    vals = sorted(_recent_samples(
        _eta_buckets().get(_eta_key(job.get("route"),
                                    (job.get("params") or {}).get("steps")), [])))
    if len(vals) < ETA_MIN_SAMPLES:
        return None
    n = len(vals)

    def pct(p: float) -> float:
        return vals[min(n - 1, int(round((n - 1) * p)))]

    out = {"low": round(pct(0.25), 1), "high": round(pct(0.85), 1),
           "median": round(pct(0.5), 1), "samples": n}
    started = job.get("gen_started_at")
    if started:
        try:
            out["elapsed"] = round((datetime.now() - datetime.fromisoformat(started)).total_seconds(), 1)
        except ValueError:
            pass
    return out


INTERPOLATION_PROGRESS = {}
INTERPOLATION_PROGRESS_LOCK = threading.Lock()


@app.get("/api/video/interpolate/progress/<token>")
def api_video_interpolate_progress(token):
    with INTERPOLATION_PROGRESS_LOCK:
        entry = INTERPOLATION_PROGRESS.get(token)
    percent = 0
    if entry:
        progress, duration = entry
        if duration > 0:
            try:
                for line in progress.read_text().splitlines():
                    key, _, value = line.partition("=")
                    if key == "out_time_us" and value.isdigit():
                        percent = max(percent, min(99, int(int(value) / (duration * 10000))))
            except FileNotFoundError:
                pass
    return jsonify({"percent": percent}), 200, {"Cache-Control": "no-store"}


@app.post("/api/video/interpolate")
def api_video_interpolate():
    quota_err = _check_storage_quota(g.user)
    if quota_err:
        return quota_err
    data = request.get_json(silent=True) or {}
    name = str(data.get("file") or "")
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+\.(webm|mp4)", name):
        return jsonify({"error": "视频路径不合法"}), 400
    try:
        fps = int(data.get("fps") or 32)
    except (TypeError, ValueError):
        fps = 32
    if fps not in (32, 48):
        return jsonify({"error": "只支持 32 或 48fps"}), 400
    src = OUT_DIR / name
    if not src.is_file():
        return jsonify({"error": "视频不存在"}), 404
    ff = shutil.which("ffmpeg")
    if not ff:
        try:
            import imageio_ffmpeg
            ff = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:  # noqa: BLE001
            return jsonify({"error": "服务器缺少 ffmpeg"}), 500
    outdir = OUT_DIR / "merged"
    outdir.mkdir(parents=True, exist_ok=True)
    out = outdir / f"interp_{fps}_{datetime.now().strftime('%Y%m%d-%H%M%S')}_{uuid.uuid4().hex[:4]}.mp4"
    token = str(data.get("progress_token") or "")
    if token and not re.fullmatch(r"[a-f0-9]{32}", token):
        return jsonify({"error": "补帧进度标识不合法"}), 400
    t0 = time.time()
    command = [ff, "-y", "-i", str(src),
               "-vf", f"minterpolate=fps={fps}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
               "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)]
    try:
        with tempfile.TemporaryDirectory(prefix="interpolation-") as tmp:
            progress = Path(tmp) / "progress.txt"
            if token:
                probe = subprocess.run([ff, "-hide_banner", "-i", str(src)],
                                       capture_output=True, text=True, timeout=10)
                match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", probe.stderr)
                duration = (int(match[1]) * 3600 + int(match[2]) * 60 + float(match[3])) if match else 0
                with INTERPOLATION_PROGRESS_LOCK:
                    if token in INTERPOLATION_PROGRESS:
                        return jsonify({"error": "补帧任务已在处理"}), 409
                    INTERPOLATION_PROGRESS[token] = (progress, duration)
            try:
                proc = subprocess.run(
                    command[:1] + ["-nostats", "-progress", str(progress)] + command[1:],
                    capture_output=True, text=True, timeout=900,
                )
            finally:
                if token:
                    with INTERPOLATION_PROGRESS_LOCK:
                        INTERPOLATION_PROGRESS.pop(token, None)
    except subprocess.TimeoutExpired:
        out.unlink(missing_ok=True)
        return jsonify({"error": "补帧超时，请重试"}), 504
    if proc.returncode != 0 or not out.is_file() or out.stat().st_size < 1000:
        return jsonify({"error": "补帧失败: " + (proc.stderr or "")[-300:]}), 500
    seconds = round(time.time() - t0, 1)
    rel = f"merged/{out.name}"
    job_id = "interp-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    now = datetime.now().isoformat(timespec="seconds")
    job = {
        "id": job_id, "owner_id": g.user["id"], "instance": "", "platform": "", "route": "interp", "mode": "interp",
        "params": {"fps": fps}, "meta": {"interpolated": True, "fps": fps, "sources": [name]},
        "seed_mode": "random", "seed": None, "stop_after": False,
        "status": "done", "error": None, "total": 1, "done": 1, "failed": 0,
        "created": now,
        "items": [{"idx": 0, "status": "done", "file": rel, "started_at": now,
                   "finished_at": now, "gen_seconds": seconds}],
        "timings": {"phases": {"interpolate": seconds}, "items": {"0": seconds}, "total": seconds},
    }
    with JOBS_LOCK:
        JOBS[job_id] = job
        _save_jobs()
    return jsonify({"ok": True, "file": rel, "job_id": job_id})


def concat_input_info(ffmpeg, path):
    probe = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path)],
                           capture_output=True, text=True, timeout=10)
    report = probe.stderr
    duration = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", report)
    video = next((line for line in report.splitlines() if "Video:" in line), "")
    dimensions = re.search(r"\b(\d{2,5})x(\d{2,5})\b", video)
    rate = re.search(r"(\d+(?:\.\d+)?) fps\b", video)
    if not duration or not dimensions:
        raise ValueError(f"无法读取视频时长或尺寸：{path.name}")
    seconds = int(duration[1]) * 3600 + int(duration[2]) * 60 + float(duration[3])
    return {
        "seconds": seconds, "width": int(dimensions[1]), "height": int(dimensions[2]),
        "fps": float(rate[1]) if rate else 24,
        "audio": any("Audio:" in line for line in report.splitlines() if "Stream #" in line),
    }


@app.post("/api/video/concat")
def api_video_concat():
    quota_err = _check_storage_quota(g.user)
    if quota_err:
        return quota_err
    data = request.get_json(silent=True) or {}
    files = data.get("files")
    if not isinstance(files, list):
        return jsonify({"error": "缺少视频列表"}), 400
    paths = []
    for raw in files[:20]:
        name = str(raw or "")
        if not re.fullmatch(r"[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+\.(webm|mp4)", name):
            return jsonify({"error": "视频路径不合法"}), 400
        path = OUT_DIR / name
        if not path.is_file():
            return jsonify({"error": f"视频不存在: {name}"}), 404
        paths.append(path)
    if len(paths) < 2:
        return jsonify({"error": "至少需要两段视频"}), 400
    ff = shutil.which("ffmpeg")
    if not ff:
        try:
            import imageio_ffmpeg
            ff = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:  # noqa: BLE001
            return jsonify({"error": "服务器缺少 ffmpeg"}), 500
    outdir = OUT_DIR / "merged"
    outdir.mkdir(parents=True, exist_ok=True)
    out = outdir / f"merged_{datetime.now().strftime('%Y%m%d-%H%M%S')}_{uuid.uuid4().hex[:4]}.mp4"
    t0 = time.time()
    try:
        clips = [concat_input_info(ff, path) for path in paths]
        width = clips[0]["width"] // 2 * 2
        height = clips[0]["height"] // 2 * 2
        fps = max(clip["fps"] for clip in clips)
        keep_audio = any(clip["audio"] for clip in clips)
        command = [ff, "-y", "-filter_complex_threads", "2"]
        filters, streams = [], []
        for i, (path, clip) in enumerate(zip(paths, clips)):
            command.extend(["-i", str(path)])
            filters.append(
                f"[{i}:v:0]scale={width}:{height}:force_original_aspect_ratio=decrease:"
                f"force_divisible_by=2,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,"
                f"setsar=1,fps={fps},format=yuv420p,setpts=PTS-STARTPTS[v{i}]"
            )
            streams.append(f"[v{i}]")
            if keep_audio:
                audio = (f"[{i}:a:0]aresample=48000:async=1:first_pts=0,"
                         "aformat=channel_layouts=stereo,apad"
                         if clip["audio"] else "anullsrc=r=48000:cl=stereo")
                filters.append(f"{audio},atrim=duration={clip['seconds']},asetpts=PTS-STARTPTS[a{i}]")
                streams.append(f"[a{i}]")
        audio_output = "[outa]" if keep_audio else ""
        filters.append("".join(streams) + f"concat=n={len(clips)}:v=1:a={int(keep_audio)}[outv]{audio_output}")
        command.extend(["-filter_complex", ";".join(filters), "-map", "[outv]"])
        if keep_audio:
            command.extend(["-map", audio_output, "-c:a", "aac", "-b:a", "160k"])
        command.extend(["-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                        "-threads", "4", "-movflags", "+faststart", str(out)])
        result = subprocess.run(command, capture_output=True, text=True, timeout=900)
        if result.returncode != 0 or not out.is_file() or out.stat().st_size < 1000:
            detail = result.stderr.strip().splitlines()
            raise ValueError(detail[-1] if detail else "未生成有效视频")
        duration = concat_input_info(ff, out)["seconds"]
        expected = sum(clip["seconds"] for clip in clips)
        if duration + max(0.35, len(clips) / fps) < expected:
            raise ValueError("合并结果时长不足，片段可能缺失")
    except (ValueError, subprocess.TimeoutExpired) as exc:
        out.unlink(missing_ok=True)
        return jsonify({"error": "拼接失败：" + str(exc)[-180:]}), 500
    seconds = round(time.time() - t0, 1)
    rel = f"merged/{out.name}"
    job_id = "merge-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    now = datetime.now().isoformat(timespec="seconds")
    job = {
        "id": job_id, "owner_id": g.user["id"], "instance": "", "platform": "", "route": "merge", "mode": "merge",
        "params": {}, "meta": {"merged": True, "sources": [str(f) for f in files], "duration": duration},
        "seed_mode": "random", "seed": None, "stop_after": False,
        "status": "done", "error": None, "total": 1, "done": 1, "failed": 0,
        "created": now,
        "items": [{"idx": 0, "status": "done", "file": rel, "started_at": now,
                   "finished_at": now, "gen_seconds": seconds}],
        "timings": {"phases": {"merge": seconds}, "items": {"0": seconds}, "total": seconds},
    }
    with JOBS_LOCK:
        JOBS[job_id] = job
        _save_jobs()
    return jsonify({"ok": True, "file": rel, "job_id": job_id, "duration": duration})


@app.get("/api/timings/stats")
def api_timing_stats():
    # 统计只给本人看：普通用户不该知道全站一共生成了多少张（只有管理员看全量）
    scope_all = g.user.get("role") == "admin"
    me = g.user.get("id")
    with JOBS_LOCK:
        snapshot = dict(JOBS)

    def _mine(owner_id) -> bool:
        return scope_all or (owner_id is not None and owner_id == me)

    rows: list[tuple[float, dict]] = []
    try:
        lines = TIMINGS_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for line in lines:
        try:
            rec = json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        # 老记录没有 owner_id：靠 JOBS 反查；查不到归属的一律不算给普通用户
        job = snapshot.get(rec.get("job_id"), {})
        if not _mine(rec.get("owner_id", job.get("owner_id"))):
            continue
        vals = rec.get("items_done") if isinstance(rec.get("items_done"), dict) else (rec.get("items") or {})
        for v in vals.values():
            if isinstance(v, (int, float)) and v > 0:
                rows.append((float(v), rec))
    logged = {rec.get("job_id") for _, rec in rows}
    for job in snapshot.values():
        if not _mine(job.get("owner_id")):
            continue
        if job["id"] in logged or job.get("route") in ("merge", "interp"):
            continue
        for it in job.get("items") or []:
            gs = it.get("gen_seconds")
            if it.get("status") == "done" and isinstance(gs, (int, float)) and gs > 0:
                rows.append((float(gs), {"job_id": job["id"], "platform": job.get("platform"),
                                         "route": job.get("route"), "mode": job.get("mode"),
                                         "steps": (job.get("params") or {}).get("steps")}))
    by_route: dict[str, list[float]] = {}
    by_media: dict[str, list[float]] = {"images": [], "i2v": []}
    for v, rec in rows:
        by_route.setdefault(rec.get("route") or "unknown", []).append(v)
        job = snapshot.get(rec.get("job_id"), {})
        route = rec.get("route") or job.get("route") or ""
        mode = rec.get("mode") or job.get("mode")
        if route in ("merge", "interp") or mode in ("merge", "interp"):
            continue
        if "i2v" in (route, mode):
            by_media["i2v"].append(v)
        elif (route in ("edit", "faceswap", "pose", "vnccs", "t2i", "compose", "smart_pose")
              or str(route).startswith("compose_")
              or mode in ("edit", "faceswap", "smart_pose", "compose")):
            by_media["images"].append(v)
    recent = [{"job_id": rec.get("job_id"), "route": rec.get("route"),
               "platform": rec.get("platform"), "steps": rec.get("steps"),
               "seconds": round(v, 1)} for v, rec in rows[-30:][::-1]]
    return jsonify({
        "scope": "all" if scope_all else "self",
        "overall": _timing_stats([v for v, _ in rows]),
        "by_media": {key: _timing_stats(vals) for key, vals in by_media.items()},
        "by_route": [{"route": r, **_timing_stats(vals)} for r, vals in sorted(by_route.items())],
        "recent": recent,
    })


MODEL_FILES = [
    ("主模型 qwen_image_2.1", "diffusion_models/qwen_image_2.1_int8_convrot.safetensors", 7256783064),
    ("文本编码器 qwen3vl_8b", "text_encoders/qwen3vl_8b_int8_convrot.safetensors", 9350798360),
    ("VAE", "vae/qwen_image_2.1_vae_bf16.safetensors", 675509688),
    ("人像 LoRA", "loras/qwen2_1-femaledVaginus-nsfw-v1_3-fine_L22-31.safetensors", 637587392),
    ("编辑 LoRA", "loras/qwen21-nsfw-image-edit.safetensors", 83943552),
    ("VNCCS 姿势 LoRA", "loras/VNCCS_QI2_PoseStudioV1.1.safetensors", 159436408),
]


@app.get("/api/env/inspect/<instance_id>")
def api_env_inspect(instance_id: str):
    try:
        info = instance_info(instance_id)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": f"实例查询失败: {str(exc)[:120]}"}), 400
    if info.get("status") != "running":
        return jsonify({
            "status": info.get("status"), "ready": False, "items": [],
            "note": "实例未运行，无法检查；点「开始配置」会自动开机并安装",
        })

    pairs = " ".join(f"{p}:{s}" for _, p, s in MODEL_FILES)
    cmd = (
        f'for pair in {pairs}; do p=${{pair%:*}}; s=${{pair#*:}}; f=/workspace/ComfyUI/models/$p; '
        'if [ -f "$f" ]; then echo "M|$p|$(stat -c%s "$f")"; else echo "M|$p|0"; fi; done; '
        '[ -f /root/pose-skill/scripts/qwen_pose_test.py ] && echo "S|1" || echo "S|0"; '
        '[ -d /workspace/ComfyUI/custom_nodes/ComfyUI_VNCCS_Utils ] && '
        'echo "N|$(find /workspace/ComfyUI/custom_nodes/ComfyUI_VNCCS_Utils -type f | wc -l)" || echo "N|0"; '
        'grep -q _open_memfd /workspace/ComfyUI/comfy/anonymous_file.py && echo "P|1" || echo "P|0"; '
        'curl -sf -m 4 http://127.0.0.1:18188/system_stats >/dev/null && echo "C|18188" || '
        '(curl -sf -m 4 http://127.0.0.1:8188/system_stats >/dev/null && echo "C|8188" || echo "C|0")'
    )
    try:
        host, port = ssh_target(instance_id)
        rc, out, err = _ssh(host, port, cmd, timeout=60)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": f"SSH 检查失败: {str(exc)[:120]}"}), 400

    items, ready = [], True
    for line in out.splitlines():
        if line.startswith("M|"):
            _, path, size = line.split("|", 2)
            label = next((lbl for lbl, p, _ in MODEL_FILES if p == path), path)
            expect = next((s for _, p, s in MODEL_FILES if p == path), 0)
            ok = size.isdigit() and int(size) == expect
            items.append({"name": label, "ok": ok, "detail": f"{int(size)/2**30:.2f}GB" if ok else "缺失"})
            ready = ready and ok
        elif line.startswith("S|"):
            ok = line.endswith("1")
            items.append({"name": "pose-skill", "ok": ok, "detail": "" if ok else "缺失"})
            ready = ready and ok
        elif line.startswith("N|"):
            n = int(line.split("|")[1] or 0)
            ok = n > 50
            items.append({"name": "VNCCS 节点", "ok": ok, "detail": f"{n} 个文件" if ok else "缺失/不完整"})
            ready = ready and ok
        elif line.startswith("P|"):
            ok = line.endswith("1")
            items.append({"name": "memfd 补丁", "ok": ok, "detail": "" if ok else "未打"})
            ready = ready and ok
        elif line.startswith("C|"):
            v = line.split("|")[1]
            ok = v in ("18188", "8188")
            items.append({"name": "ComfyUI", "ok": ok, "detail": f"端口 {v}" if ok else "未启动"})
            ready = ready and ok

    return jsonify({"status": "running", "ready": ready, "items": items, "note": ""})


@app.post("/api/env/jobs")
def api_env_create():
    data = request.get_json(silent=True) or {}
    instance_id = (data.get("instance_id") or "").strip()
    conn = str(data.get("conn_id") or HF_CONN).strip()
    if not instance_id:
        return jsonify({"error": "缺少实例 ID"}), 400
    try:
        info = instance_info(instance_id)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": f"实例不存在或查询失败: {str(exc)[:120]}"}), 400
    if info.get("status") in (None, "", "unknown"):
        return jsonify({"error": f"实例 {instance_id} 不存在"}), 400
    active = [j for j in ENV_JOBS.values() if j.get("status") in ("queued", "running")]
    if active:
        a = active[0]
        return jsonify({"error": f"已有环境任务在进行（{a['id']} · {a['phase']}），等它结束再提交"}), 409

    job_id = "env-" + datetime.now().strftime("%H%M%S") + "-" + uuid.uuid4().hex[:4]
    ENV_JOBS[job_id] = {
        "id": job_id, "instance": instance_id, "conn": conn,
        "status": "queued", "phase": "排队", "log": [], "error": None,
    }
    threading.Thread(target=_run_env, args=(job_id,), daemon=True).start()
    return jsonify({"job_id": job_id})


@app.get("/api/env/jobs")
def api_env_list():
    jobs = sorted(ENV_JOBS.values(), key=lambda j: j["id"], reverse=True)[:5]
    return jsonify([
        {"id": j["id"], "instance": j["instance"], "status": j["status"],
         "phase": j["phase"], "error": j.get("error")}
        for j in jobs
    ])


@app.post("/api/env/jobs/<job_id>/stop")
def api_env_stop(job_id: str):
    job = ENV_JOBS.get(job_id)
    if job is None:
        return jsonify({"error": "任务不存在"}), 404
    if job.get("status") not in ("queued", "running"):
        return jsonify({"error": "任务已结束"}), 400
    job["status"] = "stopping"
    proc = ENV_PROCS.get(job_id)
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            proc.kill()
    subprocess.run([VAST, "stop", "instance", job["instance"]], capture_output=True, timeout=120)
    job["status"] = "stopped"
    job["phase"] = "已停止"
    job["error"] = "手动停止"
    _save_env(job)
    return jsonify({"ok": True})


@app.get("/api/env/jobs/<job_id>")
def api_env_job(job_id: str):
    job = ENV_JOBS.get(job_id)
    if job is None:
        return jsonify({"error": "任务不存在"}), 404
    return jsonify({
        "status": job["status"], "phase": job["phase"],
        "error": job["error"], "log": job["log"][-100:],
    })


def _job_for_output(job_id: str, file: str) -> dict | None:
    job = JOBS.get(job_id)
    if job:
        return job
    for candidate in JOBS.values():
        if any(it.get("file") == file for it in candidate.get("items") or []):
            return candidate
    return None


@app.get("/out/<job_id>/<path:name>")
def out_file(job_id: str, name: str):
    with JOBS_LOCK:
        job = _job_for_output(job_id, f"{job_id}/{name}")
    if not job or not can_access_job(g.user, job):
        abort(404)
    image_format = STILL_IMAGE_FORMATS.get(Path(name).suffix.lower())
    if image_format is None:
        return send_from_directory(OUT_DIR / job_id, name)
    joined = safe_join(str(OUT_DIR), job_id, name)
    if joined is None or not Path(joined).is_file():
        abort(404)
    if request.args.get("preview") == "original":
        # 去水印是会员权益。这一层必须在服务端做：
        # 前端拦不住改 URL，上个月任何登录用户加 ?preview=original 就能拿到无印图。
        if not can_remove_watermark(g.user):
            return jsonify({"error": "去除水印是会员权益"}), 403
        response = send_from_directory(OUT_DIR / job_id, name, max_age=0)
        response.headers["Cache-Control"] = "private, no-cache"
        return response
    try:
        stat = Path(joined).stat()
        cache_key = f"{WATERMARK_VERSION}:{job_id}/{name}:{stat.st_mtime_ns}:{stat.st_size}"
        etag = hashlib.sha256(cache_key.encode()).hexdigest()
        if request.if_none_match.star_tag or request.if_none_match.contains_weak(etag):
            response = app.response_class(status=304)
            response.set_etag(etag)
        else:
            if Image is None:
                abort(500)
            with Image.open(joined) as original:
                display = add_watermark(ImageOps.exif_transpose(original))
            content = io.BytesIO()
            options = {"JPEG": {"quality": 94}, "WEBP": {"quality": 90}}.get(image_format, {})
            display.save(content, image_format, **options)
            content.seek(0)
            response = send_file(content, download_name=Path(name).name, etag=etag)
    except FileNotFoundError:
        abort(404)
    except (OSError, ValueError):
        abort(500)
    response.headers["Cache-Control"] = "private, no-cache"
    return response


# 这两个 URL 的内容取决于登录态：同一个 `/` 既可能是工作台也可能是登录页。
# 所以必须 conditional=False —— 不允许条件请求。
#
# 踩过的坑（2026-12-10）：给页面配了 no-cache 之后，浏览器会带
# If-Modified-Since 回来。未登录时服务端要发 login.html（mtime 12:25），
# 而浏览器缓存的是 index.html（mtime 15:05）；Werkzeug 判断
# 「login.html 没比 15:05 更新」→ 回 304 → 浏览器继续显示缓存里的工作台。
# 用户看到的就是「登录页消失了」。Cloudflare 又会剥掉 ETag，
# 浏览器只能退回 If-Modified-Since，正好撞上这条路径。
# 结论：内容随会话变的 URL 一律不参与条件请求。
# ---------- 登录页服务端渲染社交登录按钮 ----------
# 为什么要在服务端渲染：原来按钮由前端 fetch(api/auth/public-config) 后插入，
# 页面先按"没有社交登录"排版，等按钮插进来整张卡片重排一次 ——
# 用户看到的就是"刷新时页面闪一下、GitHub 按钮弹出来"。
# 把 provider 列表在服务端就确定，首帧布局即最终布局，没有位移。
OAUTH_BTN_LABEL = {"github": "GitHub", "google": "Google"}
OAUTH_BTN_ICON = {
    "github": ("<svg viewBox=\"0 0 16 16\" fill=\"currentColor\" aria-hidden=\"true\"><path d=\"M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82a7.4 7.4 0 0 1 2-.27c.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 0 0 0 16 8c0-4.42-3.58-8-8-8z\"/></svg>"),
    "google": ("<svg viewBox=\"0 0 16 16\" aria-hidden=\"true\"><path fill=\"#4285F4\" d=\"M15.5 8.2c0-.5-.05-.9-.13-1.3H8v2.5h4.2c-.18 1-.73 1.8-1.55 2.4v2h2.5c1.46-1.35 2.35-3.34 2.35-5.6z\"/><path fill=\"#34A853\" d=\"M8 16c2.16 0 3.97-.72 5.3-1.94l-2.5-2c-.7.47-1.6.75-2.8.75-2.14 0-3.95-1.44-4.6-3.38H.9v2.06A8 8 0 0 0 8 16z\"/><path fill=\"#FBBC05\" d=\"M3.4 9.43A4.8 4.8 0 0 1 3.15 8c0-.5.09-.98.25-1.43V4.5H.9A8 8 0 0 0 0 8c0 1.29.31 2.5.9 3.5l2.5-2.07z\"/><path fill=\"#EA4335\" d=\"M8 3.2c1.2 0 2.28.42 3.13 1.23l2.2-2.2A7.9 7.9 0 0 0 8 0 8 8 0 0 0 .9 4.5l2.5 2.07C4.05 4.63 5.86 3.2 8 3.2z\"/></svg>"),
}
_LOGIN_HTML_CACHE: dict = {"mtime": None, "raw": ""}
_LOGIN_HTML_LOCK = threading.Lock()


def _login_page_html() -> str:
    """读出 login.html，把已配置的社交登录按钮直接渲染进 HTML。

    未配置任何 provider 时原样返回（oauth-block 保持 hidden，不留空白）。
    文件按 mtime 缓存：登录页每次都要按会话决定发哪一页，不该每次都重读 28KB。
    """
    path = APP_DIR / "static" / "login.html"
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return ""
    with _LOGIN_HTML_LOCK:
        if _LOGIN_HTML_CACHE["mtime"] == mtime:
            raw = _LOGIN_HTML_CACHE["raw"]
        else:
            raw = path.read_text(encoding="utf-8")
            _LOGIN_HTML_CACHE["mtime"] = mtime
            _LOGIN_HTML_CACHE["raw"] = raw
    raw = raw.replace('data-email-enabled="false"',
                      'data-email-enabled="true"' if account_mail.enabled() else 'data-email-enabled="false"')
    try:
        providers = [p for p in oauth_enabled_providers() if p in OAUTH_BTN_LABEL]
    except Exception:  # noqa: BLE001
        providers = []
    if not providers:
        return raw.replace("<!--OAUTH_BUTTONS-->", "")
    buttons = "".join(
        '<a class="oauth-btn" href="api/auth/oauth/' + p + '/start">'
        + OAUTH_BTN_ICON[p] + "<span>使用 " + OAUTH_BTN_LABEL[p] + " 登录</span></a>"
        for p in providers
    )
    return (raw
            .replace("<!--OAUTH_BUTTONS-->", buttons)
            .replace('<div class="oauth-block" id="oauth-block" hidden>',
                     '<div class="oauth-block" id="oauth-block">'))


@app.get("/")
def index():
    user = USER_STORE.user_from_session(request.cookies.get(SESSION_COOKIE, ""))
    if user:
        return send_from_directory(APP_DIR / "static", "index.html", conditional=False)
    return Response(_login_page_html(), mimetype="text/html")


@app.get("/login")
def login_page():
    user = USER_STORE.user_from_session(request.cookies.get(SESSION_COOKIE, ""))
    if user:
        return send_from_directory(APP_DIR / "static", "index.html", conditional=False)
    return Response(_login_page_html(), mimetype="text/html")


@app.get("/advanced")
def advanced():
    return send_from_directory(APP_DIR / "static", "advanced.html")


@app.get("/account/email")
def account_email_page():
    if not account_mail.enabled():
        abort(404)
    response = send_from_directory(APP_DIR / "static", "account-email.html", conditional=False)
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.after_request
def _cache_policy(resp):
    """按资源类型分档给缓存策略。

    原来 /、/login 和**整个 /static** 都是 no-store：连条件请求都禁掉，
    用户每次打开都从机房重下整页。实测（2026-12-10）国内直连拉这一页
    246KB 要 86–99 秒（2.5KB/s），美国 VPS 只要 0.17 秒 —— 相差约 600 倍。
    也就是说 no-store 让「打开网站」在国内变成了「等一分半」。

    分档原则：
      · 页面（HTML）：no-store —— 内容随登录态变，不能缓存，
        连条件请求都禁（见 index() 上方的注释，允许 304 会导致登录页被工作台顶掉）；
      · 静态资源（图片/字体/svg）：内容不变，给 7 天长缓存；
      · 服装图集：本来就是这个策略，保持不变。
    部署新版后用户下次打开即可拿到：文件 mtime 变 → ETag 变 → 服务器回 200 新内容。
    """
    path = request.path
    if path.startswith("/static/costume_sheets/"):
        resp.headers["Cache-Control"] = "public, max-age=604800"
    elif path in ("/", "/login", "/account/email") or path.endswith(".html") or path.startswith("/api/nowpay"):
        # 页面内容随登录态变化（/ 可能是工作台也可能是登录页），
        # 所以不能缓存、也不能让浏览器拿缓存去比对 —— 否则会串页。
        # 真正的提速靠 app.css / app.js 的长缓存，HTML 只有 11.7KB(gzip)。
        resp.headers["Cache-Control"] = "no-store, must-revalidate"
        resp.headers["Vary"] = "Cookie"
    elif path.startswith("/static"):
        resp.headers["Cache-Control"] = "public, max-age=604800"
    return resp


# 安全响应头。
# CSP 逐步收紧：站点用了大量内联 <script> 和 innerHTML，直接上 script-src 'self'
# 会把界面打挂。所以先只开“不影响脚本执行”的指令：
#   frame-ancestors 'none' —— 禁止被任何页面 iframe 嵌套（防点击劫持）
#   base-uri 'self'        —— 防 <base> 标签把相对路径改到外部
#   form-action 'self'     —— 表单只能提交回本站
#   object-src 'none'      —— 禁 Flash/插件这类老式嵌入
# script-src 先不写（=不限制），避免误伤内联脚本。
CSP_POLICY = (
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "object-src 'none'"
)


@app.after_request
def _security_headers(resp):
    resp.headers.setdefault("Content-Security-Policy", CSP_POLICY)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    # 站上可能有图片/视频直链，限制敏感能力但保留摄像头/麦克风以外的常用项。
    resp.headers.setdefault("Permissions-Policy",
                            "camera=(), microphone=(), geolocation=(), payment=()")
    # HSTS 只对 HTTPS 响应有意义；回源是 http，靠 X-Forwarded-Proto 判断。
    proto = (request.headers.get("X-Forwarded-Proto") or request.scheme or "").lower()
    if proto == "https":
        resp.headers.setdefault("Strict-Transport-Security",
                                "max-age=31536000; includeSubDomains")
    return resp


_start_recovery()   # 模块末尾调用：此时所有依赖函数都已定义
if any(job.get("nowpay_image") and not job.get("nowpay_settled")
       and job.get("status") in ("done", "failed", "canceled") for job in JOBS.values()):
    _save_jobs()

# 退出时把积压的 jobs 变更写下去。_save_jobs() 有 2 秒窗口，
# 正常停止（systemctl stop / 重启部署）不应该丢掉那一段。
atexit.register(lambda: _save_jobs(force=True))


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=18700, threaded=True)
