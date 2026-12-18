# 龙湖与余杭人才签到脚本

三个独立 Python 脚本的脱敏分享副本：`tianjie_sign.py`（龙湖签到）、`tianjie_daily_task.py`（龙湖每日幸运转转）、`yh_sign.py`（余杭人才签到）。账号凭证、Cookie、风控 token、接口 API key 和钉钉密钥均已清空，代码配置区中的空字符串表示“待填入”。每位使用者必须配置自己的账号。

## 1、人操作 APP 抓包的全过程

准备：使用 Stream、Charles 或同类工具，按工具说明完成 HTTPS 抓包设置，确认能查看目标请求的 Headers 和 JSON 内容，再清空旧记录。

- **龙湖签到**：开启抓包 → 完全退出并重新打开龙湖 APP → 登录自己的账号 → 进入会员页 → 打开签到入口 → 等待页面加载完成 → 点击签到 → 若出现图形验证，在 APP 内完成并按页面提示继续签到 → 等待成功提示或今日已签状态 → 停止抓包 → 导出 HAR。
- **龙湖每日幸运转转**：开启抓包 → 重新打开龙湖 APP → 进入会员页 → 点击“幸运转盘／每日幸运转转”入口 → 等待转盘加载完成 → 有免费机会时按 APP 提示领取并抽一次 → 等待结果显示 → 停止抓包 → 导出 HAR。当天已无机会时，改在下次有机会时补充成功抽奖请求。
- **余杭人才签到**：开启抓包 → 重新打开杭州市民卡 APP → 登录自己的账号 → 打开余杭人才码／人才卡入口（以 APP 实际名称为准）→ 等待页面加载完成 → 点击每日签到一次 → 等待签到结果 → 停止抓包 → 导出 HAR。若没有捕获到 `changeToken`，退出人才页面后从 APP 入口重新进入并补抓。

把 HAR 和本 README 交给本机 agent 配置即可。HAR 含登录凭证和个人信息，只在本机或受信任的私有环境中交接，不提交到 GitHub；导出时需包含请求头、请求体与响应内容。不要对结果不明的抽奖连续点击。

## 2、给 agent 的配置说明

### 2.1 环境、文件与配置原则

建议 Python 3.10 或更新版本。在下载后的项目目录执行：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

Windows 激活命令为 `.venv\Scripts\activate`。`tianjie_sign.py` 仅依赖 Python 标准库；另外两个脚本需要 `requests`。龙湖签到在 Python 连接连续失败时可使用系统 `curl`；余杭脚本对换取凭证、人才平台和钉钉请求优先使用系统 `curl`，均保留证书验证。确保执行脚本的环境中 `curl --version` 可用；macOS 通常已提供，定时任务的 PATH 也应包含其所在目录。余杭脚本找不到 `curl` 时仍可尝试 Python 请求，具体连接行为见 2.4。

直接编辑各脚本顶部的配置区即可；它们目前**不会自动读取 `.env`**。配置后的脚本仅在本机保存。三个脚本互不导入；不要把龙湖 token 填入余杭脚本，也不要把登录 token 填到风控字段。

解析 HAR 的 `log.entries`；按 `startedDateTime` 选择目标域名、目标路径中最近一次业务成功的请求，不按数组顺序选第一条。忽略 `OPTIONS`，请求头名称大小写不敏感。JSON 请求体位于 `request.postData.text`；响应位于 `response.content.text`，若 `response.content.encoding == "base64"`，先解码再解析。HTTP 200 不等于业务成功。

### 2.2 `tianjie_sign.py`：龙湖签到

定位 `gw2c-hw-open.longfor.com` 下的两个 POST 接口：

```text
/lmarketing-task-api-mvc-prod/openapi/task/v1/signature/page-info
/lmarketing-task-api-mvc-prod/openapi/task/v1/signature/clock
```

优先使用 `clock` 响应 `code == "0000"` 的请求。`is_popup == 0`、无奖励信息的重复签到响应，不足以证明这组风控参数能领取下一天的奖励。

| 代码位置／字段 | 从抓包哪里取 | 配置要求 |
| --- | --- | --- |
| `TOKEN` | 签到请求头 `token`、`X-LF-UserToken` | 两者应一致；填实际值，不带字段名。 |
| `COOKIE` | 同一请求头 `Cookie` | 整段 Cookie 字符串，例如 `acw_tc=自己的值`；不要只填 Cookie 的值。没有时可空。 |
| `ACTIVITY_NO` | 请求体 `activity_no` | 按该用户当前活动填写，不能使用转盘的活动号。 |
| `DEFAULT_HEADERS["X-GAIA-API-KEY"]` | 同一请求头 `X-GAIA-API-KEY` | 必填；这是接口客户端标识，不是用户 token。 |
| `DEFAULT_HEADERS["X-LF-DXRisk-Token"]` | `clock` 请求头同名字段 | 独立的风控 token；与登录 token 分开配置。 |
| `X-LF-DXRisk-Source` | 同一请求头同名字段 | 与采集环境一致；不要把样例中的 `2` 当成通用值。 |
| `X-LF-DXRisk-Captcha-Token` | 图形验证后成功 `clock` 请求头同名字段 | 与设备风控 token 不同；按同次成功请求临时导入。模板默认 `undefined`，不要把真实验证码 token 固定为长期配置。 |
| `X-LF-Bu-Code`、`X-LF-Channel`、`User-Agent`、`Origin`、`Referer` | 同一成功请求头 | 模板有示例，按实际 APP／设备版本核对同步。 |

**临时从 HAR 加载（仅本次生效，不写回顶部常量）：**

```bash
python tianjie_sign.py --har /path/to/longfor-sign.har --check-only
python tianjie_sign.py --har /path/to/longfor-sign.har
```

`--har` 自动加载登录 token、Cookie、活动号、设备／业务请求头、`Origin`、`Referer` 和验证码 token，全部取自同一条成功签到请求。若要以后不带 `--har` 运行，agent 需把自己的长期配置值填入上表配置区，验证码 token 保持临时导入。`--token`、`--cookie`、`--risk-token` 可覆盖本次运行的对应字段。

**风控验证与参数优先级：** `8040012`、`8040016` 是 APP 会弹出验证的风控码，即使提示“网络故障”，也不应按普通连接故障反复重试。先在龙湖 APP 签到页自行完成验证，再导出成功签到 HAR 并用 `--har` 加载。登录 token、设备风控 token、验证码 token 是不同字段；新 HAR 的整组参数不会再被旧设备采集配置覆盖。验证码 token 属于当次验证，可能短期有效或一次性使用，不要把它设为长期默认值。

**图形验证的抓包对应关系（2026-12-18 更新）：** 验证服务请求可见 `POST https://ly-ver.longhu.net/api/v1`，但配置时应取验证后成功 `clock` 请求头中的 `X-LF-DXRisk-Captcha-Token`，不能直接把验证服务响应或设备采集接口的 `data` 填入该字段。此次核验中，验证前 `clock` 返回 `8040012`，验证后返回 `0000`，两次请求只有验证码 token 不同。脚本不自动完成图形验证；仅刷新设备 token 不能替代 APP 内的验证。返回 `801810`（“活动太火爆了”）时也会提示核对当前活动与整组风控参数，该错误码本身不足以确定一定需要图形验证。

`--captcha-token` 可以临时传入自己刚完成验证后的 `X-LF-DXRisk-Captcha-Token`，需要与同次风险参数匹配，优先使用完整 `--har`；`--no-notify` 可关闭本次钉钉通知，正常运行仍会签到和写记录。例如：

```bash
python tianjie_sign.py --har /path/to/verified-sign.har --no-notify
```

**连接恢复与结果核验：** 页面状态查询使用 Python 连接，连接中断时最多尝试三次；全部失败后，使用系统 `curl` 再查询一次。备用查询成功后，本次进程内该主机后续请求使用 `curl`。备用通道保留 HTTPS 证书校验，凭证通过标准输入传入，不放入子进程命令行参数；无需新增账号配置。

签到提交只发送一次；提交连接中断后查询服务端日历确认，不自动重发。`clock` 返回 `0000` 后仍核对服务器当天日历，未确认已签不会记录成功。如果已在 APP 手动签到，正常运行会同步本地记录并跳过签到提交。`--check-only` 只查询，不更新本地记录；如需同步手动签到结果并关闭通知，运行 `python tianjie_sign.py --har /path/to/verified-sign.har --no-notify`。真实账号已填好长期配置时可省略 `--har`。

**可选：纯 HTTP 刷新风控 token。** 在完整抓包中定位：

```text
GET https://ly-sta.longhu.net/udid/c1
```

选择响应 `status == 2` 且 `data` 非空的设备采集请求；保存其请求头 `Param`（完整原样保留）、`User-Agent`、`Origin`、`Referer`。不要选择响应 `status == -1 / msg == "token invalid"` 的缓存检查请求。URL 末尾有空 `?` 也可识别。

```bash
python tianjie_sign.py --import-risk-har /path/to/full.har
python tianjie_sign.py --refresh-risk
```

第一条命令仅生成本机 `tianjie_risk_http.json`；第二条仅测试获取 token，均不签到、不通知。该配置文件保存设备采集报文，不包含模板账号的值，必须由每位使用者自行导入。仅保存此文件不会自动替换正常签到的 APP 风控参数。必须显式指定 `--http-risk` 才会在打卡前通过 HTTP 取得并替换 token；如果同时使用 `--har`、`--risk-token` 或 `--captcha-token`，则优先保留这组显式参数，不调用 HTTP 刷新。

此功能复用抓包中的采集报文，**没有重新实现 `Param` 的生成算法**。已验证的范围是可取得新 token；报文长期有效期、不同设备适用性以及下一天实际领取奖励仍需使用者验证。若刷新被拒绝，脚本报错停止。不要据此承诺“永不过期”，也不要把此功能视为已经适配幸运转盘。验证码风控和业务风控可能使用不同配置，不能直接混用。

### 2.3 `tianjie_daily_task.py`：龙湖每日幸运转转

定位成功抽奖请求：

```text
POST https://gw2c-hw-open.longfor.com/llt-gateway-prod/api/v1/activity/auth/lottery/click
```

| 代码位置／字段 | 从抓包哪里取 | 配置要求 |
| --- | --- | --- |
| `AUTH_TOKEN` | 抽奖请求头 `authtoken` | 填实际值，不带 `authtoken:`。 |
| `ACW_TC_COOKIE` | 同一请求的 `Cookie` 中 `acw_tc=...` | **只填值**，不带 `acw_tc=`，与签到脚本的 `COOKIE` 格式不同。 |
| `RISK_TOKEN` | 同一请求头 `X-LF-DXRisk-Token` | 按转盘成功请求取值，不能默认复用签到值。 |
| `RISK_SOURCE` | 同一请求头 `X-LF-DXRisk-Source` | 保持与该请求一致。 |
| `RISK_CAPTCHA_TOKEN` | 同一请求头 `X-LF-DXRisk-Captcha-Token` | 没有时保留空字符串。 |
| `get_headers()` 中 `x-gaia-api-key` | 抽奖请求头同名字段 | 必填；与会员页接口的 key 分开配置。 |
| `get_headers()` 中 `bucode`、`channel`、`User-Agent` 等 | 同一抽奖请求头 | 按实际客户端核对同步。 |
| `PAGE_CONFIG_HEADERS["x-gaia-api-key"]` | 会员页 `pageConfig` 请求头同名字段 | 必填；即使使用 `--har`，此字段也需单独填写。 |
| `PAGE_CONFIG_HEADERS` 中版本、渠道、包名等 | 同一会员页请求头 | 按实际 APP 版本同步，接口版本变化时核对 `PAGE_CONFIG_PATH`。 |
| `ACTIVITY_NO`、`COMPONENT_NO` | 抽奖请求体 `activity_no`、`component_no`；当前页面配置 | **保持初始空字符串**。脚本每次动态发现当前活动和组件，不应硬编码历史值。 |

会员页配置请求为：

```text
POST /supera/member/api/bff/pages/v1_29_0/publicApi/v1/pageConfig
请求体：{"pageCode":"L0mine"}
```

动态发现链路：在配置响应中查找“会员页抽奖／每日幸运转转／幸运转盘”等入口的 `jumpUrl` → 提取活动号与页面号 → `GET /llt-gateway-prod/api/v1/page/info?activityNo=...&pageNo=...` → 解析 `data.info`（可能为 JSON 字符串）→ `list` 中 `comName == "turntablecom"` 的 `data.component_no`。不要回退到过期活动。

```bash
# 填好会员页 API key 后，可用成功抽奖 HAR 临时加载其余凭证：
python tianjie_daily_task.py --har /path/to/lottery.har --check-only
python tianjie_daily_task.py --har /path/to/lottery.har
```

`--har` 只接受目标 `lottery/click` 的 HTTP 200、业务 `code == "0000"` 请求。它导入的活动／组件号会被实时发现结果替换，其他凭证仅本次生效。正常执行会在符合条件时领取每日机会并抽奖一次。若提交超时或结果未知，先查询 APP／`--check-only`，不要直接重发。`862101/862102` 表示需核对风控参数，不能当成“无机会”。

结果核验：`reward_type == 0`（或字符串 `"0"`）表示“未中奖／谢谢参与”，也算一次已完成的抽奖。响应缺少可识别的结果，或每日机会已领取且剩余次数为零时，脚本会通过 `POST /llt-gateway-prod/api/v1/activity/auth/lottery/lottery-record` 查询当前活动流水，只采用北京时间当天的记录；未找到今日记录时不会直接记为成功。该查询不重复提交抽奖，也不需要新增配置字段。

### 2.4 `yh_sign.py`：余杭人才签到

| 代码字段 | 从抓包哪里取 | 注意 |
| --- | --- | --- |
| `TOKEN` | `POST https://open.iconntech.com/unifyUser/changeToken` 的 JSON 请求体 `token` | 必填；是渠道换取凭证的输入值，不是接口响应里的新 token。 |
| `APP_ID` | 同一请求体 `appId` | 必填；按原字符串填写，不能用龙湖活动号。 |
| `COMMON_HEADERS["User-Agent"]` | 同一 APP 内请求头 | 模板有示例，按实际客户端核对。 |
| `platform_headers()` 及 `get_unify_token()` 的 `sendChl`、`sendClient`、渠道参数 | 余杭页面请求头／请求体 | 模板针对市民卡入口；若换入口需根据对应抓包同步，不能只换 token。 |

脚本自动完成以下换取过程，不需要手工填写中间凭证：

```text
changeToken：请求体 {appId, token}
  → respCode == "00"，取顶层 data 作为渠道 token
getUnifyToken：请求体 {channelToken: 上一步结果, channel: "smk_app"}
  → code == "PY0000"，取 response.unifyToken
getSignFlag / sign：请求体 {accessToken: 上一步 unifyToken}
```

这里渠道 token 位于 changeToken 响应 JSON 的顶层 `data`；平台 token 位于 getUnifyToken 响应的 `response.unifyToken`。`getUnifyToken` 路径为 `/smkbusper/front/app/home/getUnifyToken`；签到状态／提交路径分别为 `/smkbusper/talent/1.0.0/getSignFlag` 和 `/smkbusper/talent/1.0.0/sign`，域名均为 `yhrcm.zzb.hzyuhang.cn`。

**请求通道更新（2026-12-18）：** 系统 `curl` 可用时，`PREFERRED_CURL_HOSTS` 中的 `open.iconntech.com`、`yhrcm.zzb.hzyuhang.cn`、`oapi.dingtalk.com` 直接使用 `curl`，处理本机 Python 请求出现 HTTP 405 或 TLS 握手失败的情况。无需增加或重新抓取配置字段，`TOKEN`、`APP_ID` 及可选的钉钉密钥仍按上表填写；不要为修复连接而更换 token 的来源。agent 配置定时任务时应在相同执行环境确认 `curl --version` 可用。

没有 `curl` 时，脚本先尝试 Python `requests`；只有换取凭证和状态查询等允许重试的请求会在连接错误／超时时最多尝试三次，随后尝试 `curl`，仍不可用则明确报错。签到提交和通知只发送一次；`curl` 请求失败后也不会切回 Python 重放。签到提交异常后仍查询服务端状态确认结果。

`curl` 的请求 URL、请求头及 JSON 正文全部通过标准输入传入，包括钉钉 URL 中的 `access_token` 和签名，不出现在子进程命令行参数中；保持证书校验，并通过 `--disable` 忽略默认 `.curlrc`。日志会遮盖已配置的登录 token 和钉钉凭证。发布副本中的 `TOKEN`、`APP_ID`、钉钉密钥和自定义日志路径均留空，本机配置后不要直接提交该私人副本。

```bash
python yh_sign.py --no-notify
```

`--no-notify` 仍会实际签到和写记录，**不是只读检查**。本脚本没有 `--har` 自动导入，也没有 `--check-only`。如需仅验证配置，agent 可只调用换取凭证及 `get_sign_status()`，不要调用 `sign()`。状态 `1` 为可日常签到、`2` 为已签到、`4` 为日常签到已完成且有可选阅读签到机会；`2` 和 `4` 都按日常签到成功处理，脚本不会自动完成额外阅读任务。提交后（包括响应异常时）再次查询状态，以服务端确认的日常签到状态为准；失败日志会保留具体原因。

余杭签到的活动结束处理：查询状态 `signFlag == 3` 表示活动已结束或达到上限，脚本正常跳过并记录 `status: null、outcome: "ended"`，不计入成功天数；当天再次执行会跳过请求，跨天或跨月仍会重新查询。如果本次提交返回 `PY0000` 且获得的 `signNum` 是正数，随后状态变为 `3`，本次仍记为成功。状态为 `3` 且提交失败、奖励数为零／缺失，或仅看到状态 `3`，均不会据此虚构签到成功。钉钉通知会区分“正常跳过”和失败；无需新增配置字段。

### 2.5 钉钉通知（可选，三个脚本分别配置）

| 字段 | 获取及配置 |
| --- | --- |
| `DINGTALK_WEBHOOK` | 保留默认机器人发送地址；如果使用自建转发服务，按实际服务配置。 |
| `DINGTALK_ACCESS_TOKEN` | 从使用者自己的钉钉群自定义机器人 Webhook URL 中取 `access_token` 参数值。 |
| `DINGTALK_SECRET` | 从同一机器人的“安全设置 → 加签”获取密钥，包含 `SEC` 前缀。 |

这些字段来自钉钉机器人设置，**不是 APP 抓包**。不需要通知时，保持 ACCESS_TOKEN 和 SECRET 都为空，脚本会跳过通知；样例默认即关闭。

### 2.6 验证、日常运行与 agent 交付检查

先对两个龙湖脚本运行 `--check-only`，确认登录、当前活动与状态解析正常；这两个选项不领取、不签到／抽奖、不更新执行记录、不通知。再按使用者授权运行实际任务：

```bash
python tianjie_sign.py
python tianjie_daily_task.py
python yh_sign.py
```

定时运行时使用本机 Python／虚拟环境的绝对路径，并将系统时区设为实际业务时区（杭州为 Asia/Shanghai）；三个脚本各自每天执行即可。日志和记录文件保存在脚本同目录，无需从分享者处复制。

agent 交付前检查：配置来源正确、必填空值已填、未混用不同接口凭证；只在本机保存完整凭证；外发说明和终端输出隐藏敏感值；不得上传 HAR、日志、签到记录、`tianjie_risk_http.json` 或配置后的私人副本。仓库中的 `.gitignore` 只防止常见本机文件误提交，**不能阻止已填入 Python 文件的凭证被提交**，提交前仍需检查 diff。
