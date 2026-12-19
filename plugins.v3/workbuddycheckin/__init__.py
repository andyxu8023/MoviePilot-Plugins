from datetime import datetime
from threading import Lock
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger
from app.core.config import settings

try:
    from app.sdk.plugin import _PluginBase
    from app.sdk.logging import logger
except ModuleNotFoundError as exc:
    if exc.name not in ("app.sdk", "app.sdk.plugin", "app.sdk.logging"):
        raise
    from app.plugins import _PluginBase
    from app.log import logger

from .client import ALREADY, CheckinError, DEFAULT_DOMAIN, check_status, claim

TZ = ZoneInfo("Asia/Shanghai")
# 用户本机登录态文件路径，展示在配置表单的说明条里。
AUTH_FILE = r"%LOCALAPPDATA%\CodeBuddyExtension\Data\Public\auth\workbuddy-desktop.info"
DEFAULT = {
    "enabled": False,
    "cron": "35 8 * * *",
    "domain": DEFAULT_DOMAIN,
    "access_token": "",
    "uid": "",
    "notify": True,
}
RUN_LOCK = Lock()


class WorkBuddyCheckin(_PluginBase):
    """WorkBuddy（CodeBuddy）每日签到插件，凭客户端 Bearer accessToken + uid 调用官方签到接口。"""

    plugin_name = "WorkBuddy 签到"
    plugin_desc = "每天自动领取 WorkBuddy「Buddy 加油站」签到积分，不参与其它活动。"
    plugin_icon = "https://raw.githubusercontent.com/andyxu8023/MoviePilot-Plugins/main/icons/workbuddy.png"
    plugin_version = "1.0.0"
    plugin_author = "左岸"
    author_url = "https://github.com/andyxu8023"
    plugin_config_prefix = "workbuddycheckin_"
    plugin_order = 50
    auth_level = 2

    _enabled = False
    _notify = True
    _cron = "35 8 * * *"
    _domain = DEFAULT_DOMAIN
    _access_token = ""
    _uid = ""
    _trigger = None
    _config_error = ""

    def init_plugin(self, config=None):
        """读取配置并安排签到计划。"""
        config = {**DEFAULT, **(config or {})}
        self._enabled = bool(config["enabled"])
        self._notify = bool(config["notify"])
        self._domain = str(config.get("domain") or "").strip() or DEFAULT_DOMAIN
        self._access_token = str(config.get("access_token") or "").strip()
        self._uid = str(config.get("uid") or "").strip()
        self._cron = str(config["cron"]).strip()
        self._config_error = ""
        self._trigger = None
        try:
            self._trigger = CronTrigger.from_crontab(self._cron, timezone=TZ)
        except ValueError:
            self._config_error = "Cron 无效：请填写五段表达式，例如 35 8 * * *。"
            logger.warning("WorkBuddy 签到：" + self._config_error)

    def get_state(self):
        """返回插件是否处于可调度状态。"""
        return self._enabled and self._trigger is not None

    @staticmethod
    def get_command():
        """本插件不提供远程命令。"""
        return []

    def get_api(self):
        """本插件不提供自定义接口。"""
        return []

    def get_form(self):
        """返回配置表单与默认配置，令牌用密码框避免肩窥。"""
        content = [
            {"component": "VSwitch", "props": {"model": "enabled", "label": "启用自动签到"}},
            {"component": "VTextField", "props": {"model": "cron", "label": "签到时间（五段 Cron，北京时间）"}},
            {"component": "VTextField", "props": {"model": "domain", "label": "接口域名",
                                                  "placeholder": "默认 www.codebuddy.cn，以登录态里的 domain 为准"}},
            {"component": "VAlert", "props": {"type": "info"}, "content": [
                {"component": "div", "props": {"style": "overflow-wrap:anywhere"},
                 "text": "登录态文件：%s" % AUTH_FILE},
                {"component": "div", "text": "打开后复制两个值：① auth.accessToken 的 envelope 值 → 会话令牌；② account.uid 的值 → 账号 uid"},
            ]},
            {"component": "VTextField", "props": {"model": "access_token", "label": "会话令牌 accessToken",
                                                  "type": "password", "autocomplete": "new-password",
                                                  "placeholder": "粘贴 auth.accessToken 的 envelope 值"}},
            {"component": "VTextField", "props": {"model": "uid", "label": "账号 uid",
                                                  "placeholder": "粘贴 account.uid 的值"}},
            {"component": "VSwitch", "props": {"model": "notify", "label": "发送签到结果通知"}},
        ]
        return [{"component": "VForm", "content": content}], DEFAULT.copy()

    def get_page(self):
        """详情页展示最近结果与凭据状态，只显示是否配置不显示内容。"""
        last = self.get_data("last_run") or {}
        text = self._config_error or (("%s：%s" % (last["time"], last["message"])) if last else "尚未运行。")
        missing = []
        if not self._access_token:
            missing.append("accessToken")
        if not self._uid:
            missing.append("uid")
        cred_text = ("凭据：已配置（域名 %s）" % self._domain if not missing
                     else "凭据：缺少 " + "、".join(missing) + "，请在配置中填写")
        return [
            {"component": "VAlert", "props": {"type": "info", "text": text}},
            {"component": "VAlert", "props": {"type": "warning" if missing else "info", "text": cred_text}},
        ]

    def get_service(self):
        """按配置的 Cron 注册每日签到服务。"""
        if not self.get_state():
            return []
        return [{"id": "WorkBuddyCheckin.Daily", "name": "WorkBuddy 签到",
                 "trigger": self._trigger, "func": self.checkin, "kwargs": {}}]

    def checkin(self):
        """查询今日状态后（如未签到）提交一次签到。"""
        if not self.get_state() or not RUN_LOCK.acquire(blocking=False):
            return
        try:
            proxy = (settings.PROXY_HOST or "").strip()
            try:
                if not self._access_token or not self._uid:
                    raise CheckinError("未配置 accessToken 或 uid；请按说明从客户端抓包或登录态获取后填写")
                state = check_status(self._domain, self._access_token, self._uid, proxy=proxy)
                streak = state.get("streak_days")
                credit = state.get("daily_credit")
                if state.get("today_checked_in"):
                    message = "今日已签到，本次未重复提交（连续 %s 天，今日积分 %s）" % (streak, credit)
                else:
                    result = claim(self._domain, self._access_token, self._uid, proxy=proxy)
                    if result is ALREADY:
                        message = "今日已签到（站点确认）"
                    else:
                        got = result.get("credit") or result.get("daily_credit") or credit
                        message = "签到成功，+%s 积分，连续 %s 天" % (got, result.get("streak_days") or streak)
                logger.info("WorkBuddy 签到：" + message)
            except CheckinError as exc:
                message = str(exc)
                logger.warning("WorkBuddy 签到：" + message)
            except Exception as exc:
                message = "运行异常（%s）；请检查部署与配置中的凭据。" % type(exc).__name__
                logger.warning("WorkBuddy 签到：" + message)
            self.save_data("last_run", {"time": datetime.now(TZ).isoformat(timespec="seconds"),
                                        "message": message})
            if self._notify:
                self.post_message(title=self.plugin_name, text=message)
        finally:
            RUN_LOCK.release()

    def stop_service(self):
        """停止插件服务并关闭启用状态。"""
        self._enabled = False
