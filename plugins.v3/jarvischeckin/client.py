"""Client for Jarvis (jarvisai.to) web session refresh and perks check-in routes.

Jarvis 的签到页（/perks/）使用浏览器登录后的 JWT access_token 作为 Bearer 凭据，
放在页面 static 脚本的 localStorage 里：
    refresh_token    用于调用 POST /api/v1/auth/refresh 换取短期 access_token
    auth_token       短期 access_token（本插件不要求填写）
本模块只调用「续期会话 + 读今日状态 + 提交签到」三个接口，不打开补给箱、
不调用邀请或其它活动接口。

接口（实测自站点前端）：
    POST /api/v1/auth/refresh          请求体 {"refresh_token": "..."}
    GET  /perks/api/status             查询今日签到状态
    POST /perks/api/checkin            提交签到
鉴权头：Authorization: Bearer <access_token>
"""
import json
from urllib.parse import urlsplit

import requests

BASE = "https://jarvisai.to"
REFRESH_PATH = "/api/v1/auth/refresh"
PERKS_STATUS_PATH = "/perks/api/status"
PERKS_CHECKIN_PATH = "/perks/api/checkin"


class CheckinError(Exception):
    """签到过程中可预期的失败，消息直接展示给用户。"""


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


def _request(method, url, *, token=None, body=None, proxy=None):
    """请求 Jarvis 接口，返回 (HTTP 状态码, 解析后的 JSON)。不跟随重定向。"""
    headers = {"Accept": "application/json", "Accept-Language": "zh-CN"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if body is not None or method == "POST":
        headers["Content-Type"] = "application/json"
    status = 0
    proxies = proxy_settings(proxy)
    try:
        with requests.Session() as session:
            if proxies:
                session.trust_env = False
            with session.request(method, url, headers=headers, json=body,
                                 proxies=proxies, timeout=(15, 25),
                                 allow_redirects=False, stream=True) as response:
                status = response.status_code
                if 300 <= status < 400:
                    raise CheckinError("站点返回重定向（HTTP %d），未跟随" % status)
                raw = response.raw.read(256 * 1024, decode_content=True)
    except CheckinError:
        raise
    except (requests.RequestException, OSError, requests.packages.urllib3.exceptions.HTTPError) as exc:
        if isinstance(exc, requests.exceptions.InvalidSchema) and proxies:
            raise CheckinError("代理不可用：请检查宿主是否安装 requests 的 SOCKS 支持") from None
        mode = "MoviePilot 代理" if proxies else "未指定 MoviePilot 代理"
        raise CheckinError("站点连接失败（%s：%s）" % (mode, type(exc).__name__)) from None
    try:
        packet = json.loads(raw)
    except (ValueError, UnicodeError):
        raise CheckinError("站点返回非预期响应（HTTP %d）" % status) from None
    return status, packet


def _api_error(packet):
    """从响应里提取可读的错误描述。"""
    if not isinstance(packet, dict):
        return ""
    for key in ("error", "message", "detail"):
        value = packet.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def refresh_session(refresh_token, *, proxy=None):
    """用 refresh_token 续期会话，返回 (access_token, 站点轮换后的新 refresh_token)。"""
    if not isinstance(refresh_token, str) or not refresh_token.strip():
        raise CheckinError("未配置 refresh_token；请在插件配置中填写登录后的会话令牌")
    refresh_token = refresh_token.strip()
    if len(refresh_token) > 8192 or any(c.isspace() for c in refresh_token):
        raise CheckinError("refresh_token 格式无效；请重新登录后粘贴完整令牌")
    status, packet = _request("POST", BASE + REFRESH_PATH,
                              body={"refresh_token": refresh_token}, proxy=proxy)
    if status in (401, 403):
        raise CheckinError("续期被拒绝（HTTP %d）；请在插件配置中重新填写 refresh_token" % status)
    if not isinstance(packet, dict):
        raise CheckinError("续期响应格式异常（HTTP %d）" % status)
    if packet.get("code") not in (None, 0):
        message = _api_error(packet)
        raise CheckinError("续期未成功（HTTP %d）%s" % (status, "：" + message if message else ""))
    if not 200 <= status < 300:
        message = _api_error(packet)
        raise CheckinError("续期未成功（HTTP %d）%s" % (status, "：" + message if message else ""))
    session = packet.get("data") if isinstance(packet.get("data"), dict) else packet
    access = session.get("access_token")
    rotated = session.get("refresh_token")
    if not isinstance(access, str) or not access:
        raise CheckinError("续期响应缺少 access_token")
    if not isinstance(rotated, str) or not rotated:
        raise CheckinError("续期响应缺少新 refresh_token")
    return access, rotated


def _perks(method, path, access_token, *, body=None, proxy=None):
    """请求 /perks/api 下的接口，失败时转成可展示的 CheckinError。"""
    if not isinstance(access_token, str) or not access_token.strip():
        raise CheckinError("缺少登录凭据；请先在插件配置中填写 refresh_token")
    status, packet = _request(method, BASE + path, token=access_token.strip(),
                              body=body, proxy=proxy)
    if status in (401, 403):
        raise CheckinError("登录凭据已失效（HTTP %d）；请重新登录站点并更新 refresh_token" % status)
    if not 200 <= status < 300:
        message = _api_error(packet)
        raise CheckinError("签到接口失败（HTTP %d）%s" % (status, "：" + message if message else ""))
    if not isinstance(packet, dict):
        raise CheckinError("签到接口返回非预期响应（HTTP %d）" % status)
    if packet.get("error"):
        raise CheckinError("签到接口失败：%s" % packet.get("error"))
    return packet


def _fmt_number(value):
    """把额度/天数数字转成简洁文本，整数不带 .0。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    return "%g" % value


def _streak_text(value):
    return _fmt_number(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else "?"


def checkin_now(access_token, *, proxy=None):
    """读取今日状态后（如未签到）提交一次签到，返回给用户看的结论文本。"""
    state = _perks("GET", PERKS_STATUS_PATH, access_token, proxy=proxy)
    user = state.get("user")
    if isinstance(user, dict) and user.get("banned") is True:
        raise CheckinError("账号已被站点停用，未提交签到")
    status = state.get("checkin")
    if not isinstance(status, dict) or not isinstance(status.get("done"), bool):
        raise CheckinError("站点未返回可识别的签到状态，未提交签到")
    streak = status.get("streak")
    if status["done"] is True:
        amount = status.get("amount")
        extra = []
        if isinstance(streak, (int, float)) and not isinstance(streak, bool):
            extra.append("连续 %s 天" % _fmt_number(streak))
        if isinstance(amount, (int, float)) and not isinstance(amount, bool):
            extra.append("今日额度 $%s" % _fmt_number(amount))
        suffix = "（%s）" % "，".join(extra) if extra else ""
        return "今日已签到，本次未重复提交" + suffix

    result = _perks("POST", PERKS_CHECKIN_PATH, access_token, proxy=proxy)
    amount = result.get("amount")
    new_streak = result.get("streak", streak)
    capped = result.get("capped") is True
    cap = result.get("cap", status.get("cap"))
    if capped and not amount:
        if isinstance(cap, (int, float)) and not isinstance(cap, bool):
            return "签到攒下的额度已到 $%s 上限，今天签到不加额度，连签照算（连续第 %s 天）" % (
                _fmt_number(cap), _streak_text(new_streak))
        return "签到攒下的额度已达上限，今天签到不加额度，连签照算（连续第 %s 天）" % _streak_text(new_streak)
    if capped and isinstance(amount, (int, float)) and not isinstance(amount, bool):
        full = result.get("full")
        full_text = "$%s" % _fmt_number(full) if isinstance(full, (int, float)) and not isinstance(full, bool) else "奖励"
        cap_text = "$%s" % _fmt_number(cap) if isinstance(cap, (int, float)) and not isinstance(cap, bool) else "上限"
        return "今天应得 %s，签到额度最多 %s，本次补到上限：$%s 已到账（连续第 %s 天）" % (
            full_text, cap_text, _fmt_number(amount), _streak_text(new_streak))
    if isinstance(amount, (int, float)) and not isinstance(amount, bool):
        return "签到成功，$%s 已到账（连续第 %s 天）" % (_fmt_number(amount), _streak_text(new_streak))
    raise CheckinError("提交后的签到结果不明确，请到站点签到页核对")
