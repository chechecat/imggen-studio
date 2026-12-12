"""Alipay Vibe Pay direct checkout, legacy image quotas, and credit top-ups."""
from __future__ import annotations

import base64
import binascii
import json
import os
import re
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

GATEWAY = "https://openapi.alipay.com/gateway.do"
PRODUCT_ID = "DIRECT_a93229f1a2ae369ebe312b09315f415f"
PREFIX = "alipay.aipay.nowpaydirect."
SHANGHAI = timezone(timedelta(hours=8))
CONSUME_REASON = "ArtCat AI 生图"
REQUEST_ID = re.compile(r"[a-f0-9]{32}")


class NowPayError(Exception):
    def __init__(self, code, message="支付宝暂时无法确认结果，请稍后重试", status=503):
        super().__init__(message)
        self.code = code
        self.status = status


def _pem(path, label):
    data = Path(path).read_bytes().strip()
    if data.startswith(b"-----BEGIN "):
        return data
    return f"-----BEGIN {label}-----\n".encode() + data + f"\n-----END {label}-----\n".encode()


def _response_fields(raw):
    """Read the original signed JSON span, preserving whitespace and escapes."""
    decoder = json.JSONDecoder()
    space = re.compile(r"[ \r\t\n]*")
    pos = space.match(raw).end()
    if raw[pos:pos + 1] != "{":
        raise ValueError("invalid gateway response")
    fields = {}
    while True:
        pos = space.match(raw, pos + 1).end()
        key, pos = decoder.raw_decode(raw, pos)
        pos = space.match(raw, pos).end()
        if not isinstance(key, str) or key in fields or raw[pos:pos + 1] != ":":
            raise ValueError("invalid gateway field")
        start = space.match(raw, pos + 1).end()
        value, pos = decoder.raw_decode(raw, start)
        fields[key] = (value, raw[start:pos])
        pos = space.match(raw, pos).end()
        if raw[pos:pos + 1] == "}" and not raw[pos + 1:].strip():
            return fields
        if raw[pos:pos + 1] != ",":
            raise ValueError("invalid gateway response")


def _payment_url(value, *, allow_app=False):
    if not isinstance(value, str) or not value or len(value) > 512:
        raise NowPayError("invalid_response")
    parsed = urlsplit(value)
    host = parsed.hostname or ""
    if allow_app and parsed.scheme == "alipays" and parsed.netloc == "platformapi":
        return value
    if (parsed.scheme == "https" and not parsed.username and not parsed.password
            and (host == "alipay.com" or host.endswith(".alipay.com"))):
        return value
    raise NowPayError("invalid_response")


class NowPayClient:
    def __init__(self, app_id, private_key_path, public_key_path, return_url, app_auth_token="",
                 *, product_id=PRODUCT_ID, quota_unit="COUNT"):
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding, rsa

        self.app_id = app_id
        self.app_auth_token = app_auth_token
        self.return_url = return_url
        self.product_id = product_id
        self.quota_unit = quota_unit
        self.private_key = serialization.load_pem_private_key(
            _pem(private_key_path, "PRIVATE KEY"), password=None)
        self.public_key = serialization.load_pem_public_key(_pem(public_key_path, "PUBLIC KEY"))
        if not isinstance(self.private_key, rsa.RSAPrivateKey) or not isinstance(self.public_key, rsa.RSAPublicKey):
            raise ValueError("RSA keys required")
        self.padding = padding.PKCS1v15()
        self.hash = hashes.SHA256()

    @classmethod
    def from_env(cls, *, product_id=PRODUCT_ID, quota_unit="COUNT"):
        if os.environ.get("NOWPAY_ENABLED") != "1":
            return None
        return_url = os.environ.get("NOWPAY_RETURN_URL", "https://artcat.uk/?nowpay=return")
        parsed = urlsplit(return_url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("NOWPAY_RETURN_URL requires HTTPS")
        app_id = os.environ["ALIPAY_APP_ID"].strip()
        if not re.fullmatch(r"[0-9]+", app_id):
            raise ValueError("ALIPAY_APP_ID must be numeric")
        return cls(app_id, os.environ["ALIPAY_PRIVATE_KEY_FILE"],
                   os.environ["ALIPAY_PUBLIC_KEY_FILE"], return_url,
                   os.environ.get("ALIPAY_APP_AUTH_TOKEN", ""),
                   product_id=product_id, quota_unit=quota_unit)

    def _call(self, operation, **business):
        from cryptography.exceptions import InvalidSignature

        method = PREFIX + operation
        params = {
            "app_id": self.app_id, "method": method, "format": "JSON", "charset": "UTF-8",
            "sign_type": "RSA2", "timestamp": datetime.now(SHANGHAI).strftime("%Y-%m-%d %H:%M:%S"),
            "version": "1.0",
            "biz_content": json.dumps({**business, "out_product_id": self.product_id},
                                      ensure_ascii=False, separators=(",", ":")),
        }
        if self.app_auth_token:
            params["app_auth_token"] = self.app_auth_token
        canonical = "&".join(f"{key}={value}" for key, value in sorted(params.items()))
        signature = self.private_key.sign(canonical.encode("utf-8"), self.padding, self.hash)
        params["sign"] = base64.b64encode(signature).decode("ascii")
        request = Request(GATEWAY, data=urlencode(params).encode("ascii"), headers={
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "Accept": "application/json",
        })
        try:
            with urlopen(request, timeout=8) as response:
                raw = response.read(1_048_577)
            if len(raw) > 1_048_576:
                raise ValueError("gateway response exceeds limit")
            fields = _response_fields(raw.decode("utf-8"))
            response_key = method.replace(".", "_") + "_response"
            if response_key not in fields:
                response_key = "error_response"
            body, signed_text = fields[response_key]
            self.public_key.verify(base64.b64decode(fields["sign"][0], validate=True),
                                   signed_text.encode("utf-8"), self.padding, self.hash)
            if not isinstance(body, dict):
                raise ValueError("invalid response body")
        except (OSError, ValueError, KeyError, TypeError, binascii.Error, InvalidSignature) as exc:
            raise NowPayError("gateway_unknown") from exc
        if str(body.get("code")) != "10000":
            raise NowPayError(str(body.get("sub_code") or body.get("code") or "gateway_unknown"))
        if response_key == "error_response":
            raise NowPayError("invalid_response")
        return body

    def catalog(self):
        result = self._call("charge.query")
        matching_unit = result.get("billing_mode") == "QUANTITY" and result.get("quota_unit") == self.quota_unit
        status = result.get("capability_status")
        options = []
        if matching_unit and status == "ENABLED":
            for option in result.get("charging_options") or []:
                if (isinstance(option, dict) and isinstance(option.get("sku_id"), str)
                        and isinstance(option.get("price"), str)
                        and type(option.get("quota_amount")) is int and option["quota_amount"] > 0):
                    options.append({key: option.get(key) for key in
                                    ("sku_id", "display_name", "price", "quota_amount")})
        return {"status": status, "options": options}

    def purchase(self, user_id, sku_id, request_id):
        result = self._call("purchase.create", external_buyer_id=str(user_id), sku_id=sku_id,
                            out_request_no=f"p_{user_id}_{request_id}", callback_url=self.return_url)
        return {
            "purchase_url": _payment_url(result.get("purchase_url"), allow_app=True),
            "purchase_qr_code": _payment_url(result.get("purchase_qr_code")),
            "expire_time": result.get("expire_time"),
        }

    def balance(self, user_id):
        result = self._call("quota.query", external_buyer_id=str(user_id))
        remaining = result.get("remaining")
        if result.get("quota_unit") != self.quota_unit or type(remaining) is not int or remaining < 0:
            raise NowPayError("invalid_response")
        return remaining

    def member_catalog(self):
        result = self._call("charge.query")
        if result.get("billing_mode") != "ONE_TIME":
            raise NowPayError("invalid_member_product", "会员商品尚未配置为买断模式", 409)
        options = result.get("charging_options") or []
        from decimal import Decimal, InvalidOperation
        try:
            if not options or any(Decimal(str(option.get("price"))) != Decimal("9.99") for option in options):
                raise NowPayError("member_price_mismatch", "会员商品价格与 9.99 元不符，请检查商品配置", 409)
        except (InvalidOperation, AttributeError):
            raise NowPayError("invalid_response")
        return {"status": result.get("capability_status"), "price": "9.99"}

    def member_consult(self, user_id):
        result = self._call("purchase.consult", external_buyer_id=str(user_id), callback_url=self.return_url)
        decision = result.get("decision")
        if decision not in {"ALLOW", "PURCHASE_REQUIRED", "DENY"}:
            raise NowPayError("invalid_response")
        if result.get("valid_until") or result.get("valid_from"):
            raise NowPayError("invalid_member_product")
        data = {"decision": decision}
        if decision == "PURCHASE_REQUIRED" and result.get("capability_status") == "ENABLED":
            data.update(purchase_url=_payment_url(result.get("purchase_url"), allow_app=True),
                        purchase_qr_code=_payment_url(result.get("purchase_qr_code")))
        return data

    def verify(self, funding):
        return self._call("quota.verify", external_buyer_id=str(funding["user_id"]),
                          out_request_no=funding["request_no"], amount=funding["amount"],
                          consume_reason="ArtCat 积分充值到账" if self.quota_unit == "POINT" else CONSUME_REASON)

    def refresh(self, funding):
        return self._call("quota.refresh", external_buyer_id=str(funding["user_id"]),
                          out_request_no=funding["request_no"])


class ImageQuotaStore:
    """Confirmed Alipay debits back image jobs and can be reused if generation fails."""
    def __init__(self, connect):
        self.connect = connect

    def init_db(self):
        with closing(self.connect()) as con, con:
            con.executescript("""
                CREATE TABLE IF NOT EXISTS nowpay_purchase_intents (
                    user_id INTEGER NOT NULL,
                    request_id TEXT NOT NULL,
                    sku_id TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (user_id, request_id)
                );
                CREATE TABLE IF NOT EXISTS nowpay_funding (
                    request_no TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    amount INTEGER NOT NULL CHECK (amount > 0),
                    state TEXT NOT NULL CHECK (state IN ('pending', 'funded', 'failed'))
                );
                CREATE INDEX IF NOT EXISTS nowpay_funding_owner ON nowpay_funding(user_id, state);
                CREATE UNIQUE INDEX IF NOT EXISTS nowpay_funding_pending
                    ON nowpay_funding(user_id) WHERE state = 'pending';
                CREATE TABLE IF NOT EXISTS nowpay_image_jobs (
                    job_id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    submit_id TEXT,
                    charged INTEGER NOT NULL CHECK (charged >= 0),
                    prepared_job TEXT,
                    UNIQUE (user_id, submit_id)
                );
                CREATE INDEX IF NOT EXISTS nowpay_image_jobs_owner ON nowpay_image_jobs(user_id);
            """)

    @staticmethod
    def _available(con, user_id):
        return con.execute("""
            SELECT coalesce((SELECT sum(amount) FROM nowpay_funding
                             WHERE user_id = ? AND state = 'funded'), 0)
                 - coalesce((SELECT sum(charged) FROM nowpay_image_jobs WHERE user_id = ?), 0)
        """, (user_id, user_id)).fetchone()[0]

    def available(self, user_id):
        with closing(self.connect()) as con:
            return self._available(con, user_id)

    def remember_purchase(self, user_id, request_id, sku_id):
        with closing(self.connect()) as con, con:
            con.execute("INSERT OR IGNORE INTO nowpay_purchase_intents(user_id, request_id, sku_id) VALUES(?,?,?)",
                        (user_id, request_id, sku_id))
            old_sku = con.execute("SELECT sku_id FROM nowpay_purchase_intents WHERE user_id=? AND request_id=?",
                                  (user_id, request_id)).fetchone()[0]
            if old_sku != sku_id:
                raise NowPayError("purchase_conflict", "购买档位已变更，请重新选择", 409)

    def _reserve_or_fund(self, job):
        user_id, amount = job["owner_id"], job["total"]
        with closing(self.connect()) as con, con:
            con.execute("BEGIN IMMEDIATE")
            submit_id = job.get("nowpay_request_id")
            existing = con.execute(
                "SELECT job_id FROM nowpay_image_jobs WHERE user_id=? AND submit_id=?",
                (user_id, submit_id)).fetchone()
            if existing:
                return existing[0], None, False
            available = self._available(con, user_id)
            if available >= amount:
                con.execute("""
                    INSERT INTO nowpay_image_jobs(job_id, user_id, submit_id, charged, prepared_job)
                    VALUES (?, ?, ?, ?, ?)
                """, (job["id"], user_id, submit_id, amount, json.dumps(job, ensure_ascii=False)))
                return job["id"], None, False
            pending = con.execute("SELECT * FROM nowpay_funding WHERE user_id=? AND state='pending'",
                                  (user_id,)).fetchone()
            if pending:
                return None, dict(pending), False
            funding = {"request_no": "image_" + uuid.uuid4().hex, "user_id": user_id,
                       "amount": amount - available}
            con.execute("INSERT INTO nowpay_funding VALUES(?, ?, ?, 'pending')",
                        (funding["request_no"], user_id, funding["amount"]))
            return None, funding, True

    def _finish_funding(self, funding, state):
        with closing(self.connect()) as con, con:
            con.execute("UPDATE nowpay_funding SET state=? WHERE request_no=? AND state='pending'",
                        (state, funding["request_no"]))
            return con.execute("SELECT state FROM nowpay_funding WHERE request_no=?",
                               (funding["request_no"],)).fetchone()[0]

    def _resolve(self, client, funding, fresh):
        try:
            if fresh:
                result = client.verify(funding)
            else:
                try:
                    result = client.refresh(funding)
                except NowPayError as exc:
                    if exc.code != "CONSUME_REQUEST_NOT_FOUND":
                        raise
                    result = client.verify(funding)
        except NowPayError as exc:
            if exc.code not in ("NOW_PAY_QUOTA_INSUFFICIENT", "gateway_unknown", "SYSTEM_ERROR"):
                raise
            if exc.code == "NOW_PAY_QUOTA_INSUFFICIENT":
                if self._finish_funding(funding, "failed") != "funded":
                    raise NowPayError("insufficient_quota", "生图次数不足，请购买次数包", 402) from exc
                return
            result = client.refresh(funding)
        self._record_result(funding, result)

    def _record_result(self, funding, result):
        if result.get("quota_unit") != "COUNT":
            raise NowPayError("invalid_response")
        status = result.get("consume_status")
        if status == "FAILED":
            if self._finish_funding(funding, "failed") != "funded":
                raise NowPayError("consume_failed", "生图次数核销未成功，请检查余额后重试", 409)
            return
        if status != "SUCCEEDED":
            raise NowPayError("consume_pending", "生图次数正在确认，请稍后重新提交")
        if type(result.get("consumed")) is not int or result["consumed"] != funding["amount"]:
            raise NowPayError("invalid_response")
        if self._finish_funding(funding, "funded") != "funded":
            raise NowPayError("invalid_response")

    def refresh_pending(self, user_id, client):
        with closing(self.connect()) as con:
            pending = con.execute("SELECT * FROM nowpay_funding WHERE user_id=? AND state='pending'",
                                  (user_id,)).fetchone()
        if pending:
            funding = dict(pending)
            self._record_result(funding, client.refresh(funding))

    def reserve(self, job, client):
        for _ in range(3):
            job_id, funding, fresh = self._reserve_or_fund(job)
            if job_id is not None:
                return job_id
            if client is None:
                raise NowPayError("disabled", "生图次数暂不可用")
            self._resolve(client, funding, fresh)
        raise NowPayError("consume_pending", "生图次数正在确认，请稍后重新提交")

    def pending_jobs(self):
        with closing(self.connect()) as con:
            return [json.loads(row[0]) for row in con.execute(
                "SELECT prepared_job FROM nowpay_image_jobs WHERE prepared_job IS NOT NULL")]

    def settle_jobs(self, terminal_jobs):
        with closing(self.connect()) as con, con:
            con.executemany("""
                UPDATE nowpay_image_jobs SET charged=min(charged, ?), prepared_job=NULL
                WHERE job_id=? AND prepared_job IS NOT NULL
            """, terminal_jobs)


class PointsTopUpStore:
    """Import confirmed Vibe Pay points into the site's credit ledger exactly once."""

    def __init__(self, user_store):
        self.user_store = user_store

    def init_db(self):
        with closing(self.user_store.connect()) as con, con:
            con.executescript("""
                CREATE TABLE IF NOT EXISTS nowpay_point_transfers (
                    request_no TEXT PRIMARY KEY,
                    product_id TEXT NOT NULL,
                    user_id INTEGER NOT NULL,
                    amount INTEGER NOT NULL CHECK (amount > 0),
                    state TEXT NOT NULL CHECK (state IN ('pending', 'funded', 'failed'))
                );
                CREATE UNIQUE INDEX IF NOT EXISTS nowpay_point_transfers_pending
                    ON nowpay_point_transfers(product_id, user_id) WHERE state='pending';
                CREATE INDEX IF NOT EXISTS nowpay_point_transfers_buyer
                    ON nowpay_point_transfers(product_id, user_id);
            """)

    def _latest(self, con, product_id, user_id):
        return con.execute(
            "SELECT * FROM nowpay_point_transfers WHERE product_id=? AND user_id=? ORDER BY rowid DESC LIMIT 1",
            (product_id, user_id),
        ).fetchone()

    def claim(self, client, user_id):
        product_id = client.product_id
        with closing(self.user_store.connect()) as con:
            prior = self._latest(con, product_id, user_id)
        funding = prior if prior and prior["state"] == "pending" else None
        fresh = False
        if not funding:
            amount = client.balance(user_id)
            if not amount:
                return 0
            with closing(self.user_store.connect()) as con, con:
                con.execute("BEGIN IMMEDIATE")
                latest = self._latest(con, product_id, user_id)
                if latest and latest["state"] == "pending":
                    funding = latest
                elif latest != prior:
                    raise NowPayError("points_balance_changed", "积分余额已变化，请刷新后重试", 409)
                else:
                    funding = {"request_no": "topup_" + uuid.uuid4().hex, "user_id": user_id, "amount": amount}
                    con.execute("INSERT INTO nowpay_point_transfers VALUES(?, ?, ?, ?, 'pending')",
                                (funding["request_no"], product_id, user_id, amount))
                    fresh = True
        try:
            if fresh:
                result = client.verify(funding)
            else:
                try:
                    result = client.refresh(funding)
                except NowPayError as exc:
                    # The gateway can give a generic error for a missing record.
                    # Reuse the stored request and amount, including after a network failure.
                    if exc.code not in ("CONSUME_REQUEST_NOT_FOUND", "unknown-sub-code",
                                        "gateway_unknown", "SYSTEM_ERROR", "isp.unknow-error"):
                        raise
                    result = client.verify(funding)
        except NowPayError as exc:
            if exc.code == "NOW_PAY_QUOTA_INSUFFICIENT":
                try:
                    result = client.refresh(funding)
                except NowPayError as lookup:
                    if lookup.code != "CONSUME_REQUEST_NOT_FOUND":
                        raise
                    raise NowPayError("consume_pending", "充值积分正在确认，请稍后刷新") from exc
            else:
                raise
        if result.get("quota_unit") != "POINT":
            raise NowPayError("invalid_response")
        if result.get("consume_status") == "FAILED":
            self._finish(funding, False)
            raise NowPayError("points_transfer_failed", "充值积分暂未到账，请刷新后重试", 409)
        if result.get("consume_status") != "SUCCEEDED":
            raise NowPayError("consume_pending", "充值积分正在确认，请稍后刷新")
        if type(result.get("consumed")) is not int or result["consumed"] != funding["amount"]:
            raise NowPayError("invalid_response")
        return self._finish(funding, True)

    def _finish(self, funding, funded):
        with closing(self.user_store.connect()) as con, con:
            con.execute("BEGIN IMMEDIATE")
            result = con.execute("UPDATE nowpay_point_transfers SET state=? WHERE request_no=? AND state='pending'",
                                 ("funded" if funded else "failed", funding["request_no"]))
            if not result.rowcount or not funded:
                return 0
            self.user_store._ledger(con, funding["user_id"], funding["amount"],
                                    "nowpay_points", funding["request_no"])
            return funding["amount"]
