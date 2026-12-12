"""Send ArtCat account emails through Resend without blocking auth requests."""
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import os
from pathlib import Path
from threading import BoundedSemaphore
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen


ACTION_TTL = {"register": 30 * 60, "verify": 30 * 60, "reset": 20 * 60}
_MESSAGES = {
    "register": ("完成 ArtCat 注册", "确认邮箱后设置密码，即可完成注册开通账号并获赠 10 积分。链接 30 分钟内有效。"),
    "verify": ("验证 ArtCat 账号邮箱", "打开链接并确认邮箱即可开通账号并获赠 10 积分。链接 30 分钟内有效。"),
    "reset": ("重置 ArtCat 密码", "打开链接设置新密码。链接 20 分钟内有效。"),
    "changed": ("ArtCat 密码已重置", "你的密码已重置，之前登录的设备已退出。若非你本人操作，请尽快联系站点管理员。"),
}
_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="account-email")
_slots = BoundedSemaphore(16)


def enabled():
    return os.environ.get("ACCOUNT_EMAIL_ENABLED") == "1"


def configuration():
    origin = os.environ.get("ACCOUNT_EMAIL_BASE_URL", "https://artcat.uk").rstrip("/")
    sender = os.environ.get("RESEND_FROM", "ArtCat <account@auth.artcat.uk>")
    key = os.environ.get("RESEND_API_KEY", "").strip()
    key_path = os.environ.get("RESEND_API_KEY_FILE", "")
    if key_path:
        key = Path(key_path).read_text(encoding="utf-8").strip()
    parsed = urlsplit(origin)
    is_local = parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost", "::1")
    if (not key or not sender or not parsed.hostname or parsed.username or parsed.password
            or parsed.path or parsed.query or parsed.fragment
            or (parsed.scheme != "https" and not is_local)):
        raise ValueError("invalid account email configuration")
    return origin, sender, key


def dispatch(config, kind, recipient, token=None, *, prepare=None):
    """Queue a bounded send. The capability exists only in memory and in the email."""
    if not _slots.acquire(blocking=False):
        return False
    try:
        _workers.submit(_send, config, kind, recipient, token, prepare)
    except RuntimeError:
        _slots.release()
        return False
    return True


def _send(config, kind, recipient, token, prepare):
    try:
        if prepare:
            token = prepare()
            if not token:
                return
        origin, sender, key = config
        subject, text = _MESSAGES[kind]
        if token:
            url = origin + "/account/email#" + urlencode({"action": kind, "token": token})
            text += "\n\n" + url + "\n\n如果你没有发起此操作，可以忽略这封邮件。"
        payload = {"from": sender, "to": [recipient], "subject": subject, "text": text}
        email_request = Request("https://api.resend.com/emails", method="POST",
                                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                headers={"Authorization": "Bearer " + key,
                                         "Content-Type": "application/json; charset=utf-8",
                                         "User-Agent": "ArtCat/1.0 (https://artcat.uk)"})
        with urlopen(email_request, timeout=10) as response:
            response.read(16_384)
    except Exception as exc:
        logging.getLogger(__name__).warning("Resend %s email failed (%s)",
                                            kind, getattr(exc, "code", type(exc).__name__))
    finally:
        _slots.release()
