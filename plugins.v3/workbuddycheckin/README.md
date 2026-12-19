# WorkBuddy 签到（WorkBuddyCheckin）

用 WorkBuddy / CodeBuddy（腾讯）客户端（桌面 / 安卓）登录后的 Bearer 凭据，每天定时领取一次「Buddy 加油站」签到积分，不参与其它活动、不模拟点击、不消耗 AI 会话额度。

适用前提：你已经在 **Windows 电脑**上登录过 WorkBuddy 桌面端（和手机同一腾讯账号），能从本地登录态文件里拿到 `accessToken` 和 `uid`。插件只做「查询今日状态 + 领取签到」，接口幂等，重复运行不会重复领积分。

## 它解决什么

WorkBuddy 的签到入口在客户端里，手动每天点一次既麻烦又容易断签（连续第 7 天有额外大奖）。本插件把这件事变成：每天到点用你配置的 `accessToken` + `uid` 调官方接口，先查今天是否已签，没签再领取，结果写进详情页并（可选）推送通知。

## 配置项

| 字段 | 说明 |
| --- | --- |
| 启用自动签到 | 关掉后不再注册定时服务 |
| 签到时间 | 五段 Cron，**按北京时间**填写（注意 MoviePilot 的星期字段 `0=周一`，与 Linux crontab 的 `0=周日` 不同） |
| 接口域名 | 默认 `www.codebuddy.cn`，一般不用改，以登录态文件里 `auth.domain` 的值为准 |
| 会话令牌 accessToken | 密码框显示。粘贴登录态文件里 `auth.accessToken` 的 `envelope` 值，见下文获取 |
| 账号 uid | 粘贴登录态文件里 `account.uid` 的值 |
| 发送签到结果通知 | 开关。通知不指定渠道，沿用宿主「系统设置 → 通知渠道」里已启用的全部渠道 |

## 凭据怎么取（Windows 桌面端）

在 Windows 电脑上用 WorkBuddy 桌面端登录后，登录态会写进本地文件，直接从文件里复制两个值即可，**不用抓包、不用解密**。

1. 用 WorkBuddy 桌面端登录一次（和手机用同一个腾讯账号即可）。
2. 打开**资源管理器**，把下面这串地址粘到地址栏回车：

   ```
   %LOCALAPPDATA%\CodeBuddyExtension\Data\Public\auth\workbuddy-desktop.info
   ```

   > `%LOCALAPPDATA%` 是 Windows 环境变量，会自动展开成你电脑上的实际用户目录（默认 `C:\Users\<用户名>\AppData\Local`）。登录态文件属于「用户数据」，跟 WorkBuddy 装在 C 盘还是 D 盘无关。

3. 用**记事本**打开这个文件，复制两个值填进插件配置：

   | 在文件里找 | 复制什么 | 填到 |
   | --- | --- | --- |
   | `auth` → `accessToken` → `envelope` | `eyJ` 开头的那一长串 | 「会话令牌 accessToken」 |
   | `account` → `uid` | 一长串 UUID | 「账号 uid」 |

   域名一般不用改（默认 `www.codebuddy.cn`）；要确认就找 `auth` → `domain` 的值。

> ⚠️ **关于加密信封**：WorkBuddy 5.6.0 起，`auth.accessToken` 不再是明文，而是加密信封 `{ "$wbEncrypted": 1, "envelope": "eyJ..." }`。**直接把 `envelope` 的值（`eyJ` 开头那串）贴进插件即可**，插件会自动解密还原成可用凭据，不需要你手动解密。如果你的版本更老，`auth.accessToken` 直接就是明文 JWT（`eyJ` 开头、三段用 `.` 连接），同样直接复制整串即可。

> 这个凭据有效期约 28 天（部分版本 55~60 天），到期后重新打开文件复制一次新的 `envelope` 值即可（客户端会自动刷新并重新加密落盘）。

凭据只存在 MoviePilot 的插件配置里，不外传、不落盘到别处。

## 一次签到做了什么

1. `POST /v2/billing/meter/checkin-activity-status`：读今日状态（是否已签、连续天数、今日积分）。
2. 已签到就**不再提交**；未签到才 `POST /v2/billing/meter/daily-checkin` 领取。
3. 领取到的积分与连续天数写进通知文本。

整个过程在同一进程内加锁，重复触发不会并发跑。

## 失败时的口径

| 现象 | 含义 / 处理 |
| --- | --- |
| `凭据无效或已过期（HTTP 401/403）` | accessToken 过期或 uid/域名不匹配；重新打开登录态文件复制新的 envelope 值更新 |
| `站点返回重定向（HTTP 3xx），未跟随` | 接口地址或网关有变，插件刻意不跟随重定向，避免把令牌发给别的地址 |
| `站点连接失败（…）` | 网络或代理问题；代理沿用 MoviePilot 的 `PROXY_HOST`，`socks5://` 会按 `socks5h` 处理 |
| `查询状态失败 / 签到失败（HTTP …）` | 接口返回结构或状态变了，插件不猜状态直接报错 |

失败不做即时重试，等下一个 Cron 周期；结果与最近一次运行文本都会显示在详情页，并（可选）推送通知。

## 依赖

无新增第三方依赖，使用宿主已有的 `requests` 与 `apscheduler`。
