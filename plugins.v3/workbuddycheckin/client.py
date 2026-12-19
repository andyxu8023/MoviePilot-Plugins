"""Client for the WorkBuddy (CodeBuddy) client check-in routes.

WorkBuddy 客户端（桌面 / 安卓）登录后，会话是 Bearer accessToken + uid。本模块直接
用这两个凭据调用腾讯官方「Buddy 加油站」签到接口：先查询今日状态，再领取签到；不做
登录、不模拟点击、不碰其它接口。

WorkBuddy 5.6.0 起桌面端把 auth.accessToken 改为 $wbEncrypted 加密信封
（suite 1 / AES-256-GCM）。本模块内置解密：把信封的 base64 直接填进配置即可，
模块自动解成明文 JWT 再调用接口，无需在电脑上跑任何命令。

接口（域名以登录态文件里的 auth.domain 为准，实测国内版是 www.codebuddy.cn）：
    POST /v2/billing/meter/checkin-activity-status   查询今日状态
    POST /v2/billing/meter/daily-checkin              领取签到
鉴权头：
    Authorization: Bearer <accessToken>
    X-User-Id: <uid>
    X-Domain: <domain>
"""
import base64
import hashlib
import json
import struct
from urllib.parse import urlsplit

import requests
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

BASE_PATH = "/v2/billing/meter"
STATUS_PATH = BASE_PATH + "/checkin-activity-status"
CLAIM_PATH = BASE_PATH + "/daily-checkin"
DEFAULT_DOMAIN = "www.codebuddy.cn"

# WorkBuddy 桌面端 5.6+ 的 AtRest 加密信封解密密钥（客户端编译期常量，全网统一）。
AT_REST_SECRET = "Sik9U5aXhCdwTVEwsEySDOmDoB9r9ntFxHF1fst9LQI="

ALREADY = object()


class CheckinError(Exception):
    """签到过程中可预期的失败，消息直接展示给用户。"""


def _decrypt_envelope(envelope_b64):
    """解密 $wbEncrypted 信封（suite 1 = AES-256-GCM），返回明文 accessToken。"""
    key = hashlib.sha256(AT_REST_SECRET.encode("utf-8")).digest()
    try:
        env = json.loads(base64.b64decode(envelope_b64).decode("utf-8"))
    except Exception as exc:
        raise CheckinError("accessToken 不是有效信封：无法解析（%s）" % type(exc).__name__) from None
    if not isinstance(env, dict) or env.get("suite") != 1:
        raise CheckinError("accessToken 信封格式无法识别（suite=%s）" % env.get("suite"))

    def _u32(num):
        return struct.pack(">I", num)

    def _lenpfx(text):
        raw = text.encode("utf-8")
        return _u32(len(raw)) + raw

    aad = (b"WB-AAD\x00" + b"\x01"
           + _lenpfx("WBEV1") + _lenpfx("sym-v1")
           + _u32(env["suite"]) + _lenpfx(env["keyId"])
           + b"\x02\x00\x00")
    try:
        nonce = base64.b64decode(env["nonce"])
        tag = base64.b64decode(env["authTag"])
        ciphertext = base64.b64decode(env.get("ciphertext") or "")
        plain = AESGCM(key).decrypt(nonce, ciphertext + tag, aad)
    except Exception as exc:
        raise CheckinError("解密 accessToken 失败（%s），密钥或信封可能已更换" % type(exc).__name__) from None
    return plain.decode("utf-8")


def resolve_token(raw):
    """把配置里的 token 规整成明文 JWT：明文直接返回，加密信封自动解密。"""
    raw = (raw or "").strip()
    if not raw:
        return ""
    # 明文 JWT 是 header.payload.signature 三段，用两个点分隔
    if raw.count(".") == 2:
        return raw
    return _decrypt_envelope(raw)


def proxy_settings(proxy):
    """把 MoviePilot 代理地址换算成 requests 可用的代理字典，格式不支持时直接报错。"""
    if not proxy:
        return {}
    try:
        proxy = proxy.strip()
        scheme = urlsplit(proxy).scheme.lower()
        if scheme == "socks5":
            proxy = "socks5h:" + proxy.split(":", 1)[1]
            scheme = "socks5h"
        if scheme not in {"http", "https", "socks5h", "socks4", "socks4a"} or not urlsplit(proxy).hostname:
            raise ValueError
    except (ValueError, AttributeError):
        raise CheckinError("MoviePilot 代理地址格式不受支持") from None
    return {"http": proxy, "https": proxy}


def _post(domain, path, token, uid, proxy=None):
    """POST 到 WorkBuddy 接口，返回 (HTTP 状态码, 原始文本, 解析后的 JSON 或 None)。"""
    token = resolve_token(token)
    domain = domain.strip().rstrip("/")
    url = "https://" + domain + path
    headers = {
        "Accept": "application/json",
        "Authorization": "Bearer " + token,
        "Content-Type": "application/json",
        "X-User-Id": str(uid),
        "X-Domain": domain,
        "User-Agent": "WorkBuddy",
    }
    proxies = proxy_settings(proxy)
    try:
        with requests.Session() as session:
            if proxies:
                session.trust_env = False
            with session.post(url, headers=headers, json={}, proxies=proxies,
                              timeout=(15, 25), allow_redirects=False) as response:
                status = response.status_code
                if 300 <= status < 400:
                    raise CheckinError("站点返回重定向（HTTP %d），未跟随" % status)
                raw = response.text
                try:
                    packet = response.json()
                except ValueError:
                    packet = None
    except CheckinError:
        raise
    except (requests.RequestException, OSError) as exc:
        if isinstance(exc, requests.exceptions.InvalidSchema) and proxies:
            raise CheckinError("代理不可用：请检查宿主是否安装 requests 的 SOCKS 支持") from None
        mode = "MoviePilot 代理" if proxies else "未指定 MoviePilot 代理"
        raise CheckinError("站点连接失败（%s：%s）" % (mode, type(exc).__name__)) from None
    return status, raw, packet


def check_status(domain, token, uid, proxy=None):
    """查询今日签到状态，返回 data 字典（today_checked_in / streak_days / daily_credit）。"""
    status, _raw, packet = _post(domain, STATUS_PATH, token, uid, proxy)
    if status == 200 and isinstance(packet, dict) and packet.get("code") == 0:
        return packet.get("data") or {}
    if status in (401, 403):
        raise CheckinError("凭据无效或已过期（HTTP %d）；请重新获取 accessToken" % status)
    raise CheckinError("查询状态失败（HTTP %d）" % status)


def claim(domain, token, uid, proxy=None):
    """领取今日签到；返回 data 字典，已签到返回 ALREADY。"""
    status, raw, packet = _post(domain, CLAIM_PATH, token, uid, proxy)
    if status == 200 and isinstance(packet, dict) and packet.get("code") == 0:
        return packet.get("data") or {}
    if "已签到" in (raw or "") or (isinstance(packet, dict) and packet.get("code") == 10001):
        return ALREADY
    if status in (401, 403):
        raise CheckinError("凭据无效或已过期（HTTP %d）；请重新获取 accessToken" % status)
    raise CheckinError("签到失败（HTTP %d）" % status)
