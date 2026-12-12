"""Send ArtCat account emails through Resend without blocking auth requests."""
from concurrent.futures import ThreadPoolExecutor
from html import escape
import json
import logging
import os
from pathlib import Path
from threading import BoundedSemaphore
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen


ACTION_TTL = {"register": 30 * 60, "verify": 30 * 60, "reset": 20 * 60}
_MESSAGES = {
    "register": ("完成 ArtCat 注册", "欢迎加入 ArtCat", "设置密码后即可完成注册，并获赠 10 积分。", "设置密码并注册"),
    "verify": ("验证 ArtCat 账号邮箱", "验证你的邮箱", "请在 ArtCat 页面确认邮箱。首次验证可获赠 10 积分。", "验证邮箱"),
    "reset": ("重置 ArtCat 密码", "重置登录密码", "点击下方按钮，为你的 ArtCat 账号设置新密码。", "重置密码"),
    "changed": ("ArtCat 密码已重置", "密码已重置", "你的密码已重置，之前登录的设备已退出。若非你本人操作，请尽快联系站点管理员。", None),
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


def _message(origin, kind, token):
    subject, title, intro, label = _MESSAGES[kind]
    text = intro
    action = ""
    footer = "ArtCat 艺术工坊"
    if label:
        if not token:
            raise ValueError("missing email action token")
        url = origin + "/account/email#" + urlencode({"action": kind, "token": token})
        href = escape(url, quote=True)
        ttl = ACTION_TTL[kind] // 60
        expiry = f"链接 {ttl} 分钟内有效，请勿转发。"
        footer = "如果你没有发起此操作，请忽略这封邮件。"
        text += f"\n\n{label}\n{url}\n\n{expiry}\n{footer}"
        action = f"""
          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
            <tr><td height="24"></td></tr>
            <tr><td align="center" bgcolor="#7238ce" style="border-radius:13px;background-color:#7238ce;background-image:linear-gradient(110deg,#8b4ae7,#6326bf)">
              <a href="{href}" target="_blank" rel="noreferrer" style="display:block;padding:14px 12px;color:#ffffff;text-decoration:none;font-weight:700;font-size:17px;line-height:24px">
                <span style="color:#ffffff">{label}</span>
              </a>
            </td></tr>
            <tr><td align="center" style="padding:14px 0 22px;color:#685b81;font-size:14px;line-height:22px">{expiry}</td></tr>
            <tr><td align="left" style="border-top:1px solid #ede6f7;padding-top:18px;color:#625578;font-size:14px;line-height:22px">
              按钮无法打开？请复制下方完整链接到浏览器。
              <div style="padding-top:6px;word-break:break-all;overflow-wrap:anywhere">
                <a href="{href}" rel="noreferrer" target="_blank" style="color:#7041b6;text-decoration:underline;font-size:13px;word-break:break-all">{href}</a>
              </div>
            </td></tr>
          </table>"""
    intro_html = intro.replace("。首次", "。<br>首次") if kind == "verify" else intro
    html = f"""<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{subject}</title></head>
<body style="margin:0;padding:0;background-color:#f5f1fc;font-family:Arial,'Microsoft YaHei',sans-serif">
  <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0" bgcolor="#f5f1fc" style="table-layout:fixed">
    <tr><td align="center" style="padding:32px 12px">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="#ffffff" style="max-width:500px;table-layout:fixed;border:1px solid #e9dff8;border-radius:22px;box-shadow:0 12px 36px #eae2f9">
        <tr><td align="center" bgcolor="#f1e9ff" style="padding:23px 12px;border-radius:21px 21px 0 0;background-image:linear-gradient(115deg,#f4eeff,#eaddff);color:#381867;font-size:24px;font-weight:700">
          <span style="color:#8c54e4">✦</span> ArtCat
        </td></tr>
        <tr><td align="center" style="padding:28px 24px 24px">
          <h1 style="margin:0 0 12px;font-size:23px;line-height:32px;color:#241538">{title}</h1>
          <p style="margin:0;font-size:16px;line-height:26px;color:#55496c">{intro_html}</p>
          {action}
        </td></tr>
      </table>
      <p style="margin:18px 0 0;color:#706188;font-size:13px;line-height:22px">{footer}</p>
    </td></tr>
  </table>
</body></html>"""
    return subject, text, html


def _send(config, kind, recipient, token, prepare):
    try:
        if prepare:
            token = prepare()
            if not token:
                return
        origin, sender, key = config
        subject, text, html = _message(origin, kind, token)
        payload = {"from": sender, "to": [recipient], "subject": subject, "text": text, "html": html}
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
