"""
龙湖 APP 自动签到脚本
基于龙湖 APP 签到抓包实现

用法:
    python tianjie_sign.py
    python tianjie_sign.py --check-only      # 仅查询状态
    python tianjie_sign.py --cookie "xxx"    # 指定 cookie
    python tianjie_sign.py --har /path/login_data.har  # 从成功签到抓包加载参数
    python tianjie_sign.py --import-risk-har /path/full.har  # 一次性保存 HTTP 刷新请求
    python tianjie_sign.py --refresh-risk    # 仅测试 HTTP 获取新风控 token

8040012/8040016 是 APP 会弹出验证的风控码，不能作为普通网络故障重试。
遇到此状态，先在 APP 完成验证，再使用 --har 加载同一次成功签到的完整参数。
--check-only 只查询服务端，不修改签到记录，也不发送通知。
HTTP 刷新复用一次采集报文，已验证能取得新 token；报文长期有效期尚未验证。
正常签到使用配置中的 APP 风控参数；--http-risk 才会启用实验性的 HTTP token 替换。
验证码 token 只属于当次验证，不应作为长期默认配置反复使用。
查询连续发生连接中断时，自动尝试系统 curl，并为本次运行选择可用的连接方式。
签到提交只发送一次；连接中断后查询服务端日历确认结果。
"""

import argparse
import json
import logging
import sys
import time
import hmac
import hashlib
import base64
import urllib.parse
import urllib.request
import urllib.error
from datetime import datetime, date
import os
import traceback
import gzip
import zlib
import shutil
import subprocess
from datetime import timezone, timedelta

# ────────────────────────── 配置区 ──────────────────────────
# 分享副本：空字符串为待填配置，字段来源见 README.md。
# 登录凭证、Cookie 和风控参数需分别核对；也可使用 --har 加载。
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

TOKEN = ""

# Cookie（可选，如果不需要可留空）
COOKIE = ""

ACTIVITY_NO = ""  # 活动编号（从抓包获取，一般不变）
BASE_URL = "https://gw2c-hw-open.longfor.com"
PAGE_INFO_PATH = "/lmarketing-task-api-mvc-prod/openapi/task/v1/signature/page-info"
CLOCK_PATH = "/lmarketing-task-api-mvc-prod/openapi/task/v1/signature/clock"

# 默认请求头（token / cookie 等鉴权字段需替换为真实值）
DEFAULT_HEADERS = {
    "Host": "gw2c-hw-open.longfor.com",
    "Content-Type": "application/json;charset=UTF-8",
    "Accept": "application/json, text/plain, */*",
    "Accept-Encoding": "gzip, deflate",
    "Accept-Language": "zh-CN,zh-Hans;q=0.9",
    "Connection": "keep-alive",
    "Origin": "https://longzhu.longfor.com",
    "Referer": "https://longzhu.longfor.com/",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-site",
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 &MAIAWebKit_iOS_com.longfor.supera_1.31.2_202611261624_Default_3.3.1.0",
    "X-LF-Bu-Code": "L00602",
    "X-LF-Channel": "L0",
    "X-GAIA-API-KEY": "",
    "X-LF-DXRisk-Captcha-Token": "undefined",
    "X-LF-DXRisk-Source": "2",
    "X-LF-DXRisk-Token": ""
}

BODY = json.dumps({"activity_no": ACTIVITY_NO}).encode("utf-8")

# 钉钉机器人（不需要通知时可留空）
DINGTALK_WEBHOOK = "https://oapi.dingtalk.com/robot/send"
DINGTALK_ACCESS_TOKEN = ""
DINGTALK_SECRET = ""

# 文件路径：留空时自动使用脚本同目录下的默认日志文件
LOG_FILE = ""
LOG_FILE = LOG_FILE or os.path.join(SCRIPT_DIR, "tianjie_sign.log")
RECORD_FILE = os.path.join(SCRIPT_DIR, "tianjie_sign_record.json")
RISK_HTTP_CONFIG_FILE = os.path.join(SCRIPT_DIR, "tianjie_risk_http.json")
RISK_HTTP_URL = "https://ly-sta.longhu.net/udid/c1"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
    ],
)
log = logging.getLogger(__name__)
CURL_HOSTS = set()


# ────────────────────────── 签到记录 ──────────────────────────
def _short_error(e, max_len=100):
    """截断过长的异常信息，保留核心错误原因"""
    msg = str(e)
    if "Errno" in msg:
        idx = msg.index("Errno")
        msg = msg[idx:idx + max_len]
    elif len(msg) > max_len:
        msg = msg[-max_len:]
    return msg


def load_record():
    """加载签到记录"""
    if not os.path.exists(RECORD_FILE):
        return {}
    try:
        with open(RECORD_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_record(record):
    """保存签到记录"""
    try:
        with open(RECORD_FILE, "w", encoding="utf-8") as f:
            json.dump(record, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def get_monthly_stats():
    """获取本月累计执行天数和成功天数"""
    record = load_record()
    year_month = date.today().strftime("%Y-%m")
    month_records = record.get(year_month, {})
    total_days = len(month_records)
    success_days = sum(1 for v in month_records.values() if isinstance(v, dict) and v.get("status") is True)
    return total_days, success_days


def update_record(success, timestamp=None, error_msg=None, reward_info=None):
    """更新今日签到记录"""
    record = load_record()
    today_str = date.today().strftime("%Y-%m-%d")
    year_month = date.today().strftime("%Y-%m")

    # 当天已成功签到，不重复记录
    if year_month in record and today_str in record[year_month]:
        existing = record[year_month][today_str]
        if isinstance(existing, dict) and existing.get("status") is True:
            log.info("当天已成功签到，跳过重复记录")
            return

    if year_month not in record:
        record[year_month] = {}

    entry = {
        "status": success,
        "time": timestamp or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    }
    if error_msg:
        entry["error"] = error_msg
    if reward_info:
        entry["reward"] = reward_info

    record[year_month][today_str] = entry
    save_record(record)


def get_today_status():
    """获取今日签到状态"""
    record = load_record()
    today_str = date.today().strftime("%Y-%m-%d")
    year_month = date.today().strftime("%Y-%m")
    return record.get(year_month, {}).get(today_str, None)


# ────────────────────────── 钉钉通知 ──────────────────────────
def generate_dingtalk_sign():
    """生成钉钉机器人签名"""
    timestamp = str(round(time.time() * 1000))
    secret_enc = DINGTALK_SECRET.encode('utf-8')
    string_to_sign = '{}\n{}'.format(timestamp, DINGTALK_SECRET)
    string_to_sign_enc = string_to_sign.encode('utf-8')
    hmac_code = hmac.new(secret_enc, string_to_sign_enc, digestmod=hashlib.sha256).digest()
    sign = urllib.parse.quote_plus(base64.b64encode(hmac_code))
    return timestamp, sign


def send_dingtalk_summary(today_data=None):
    """发送包含今日状态和月度统计的钉钉通知"""
    if not DINGTALK_ACCESS_TOKEN or not DINGTALK_SECRET:
        log.info("钉钉配置为空，跳过状态通知")
        return

    if today_data is None:
        today_data = get_today_status() or {}

    status = today_data.get("status")
    exec_time = today_data.get("time", "未知")
    error_info = today_data.get("error")
    reward_info = today_data.get("reward")

    total_days, success_days = get_monthly_stats()

    if status is True:
        today_status = "✅ 成功"
        time_info = f"\n🕒 **打卡时间**: {exec_time}"
        reward_text = ""
        if reward_info:
            reward_text = f"\n🎁 **签到奖励**: {reward_info}"
    elif status is False:
        today_status = "❌ 失败"
        time_info = ""
        reward_text = ""
        if error_info:
            time_info = f"\n⚠️ **失败原因**: {error_info}"
    else:
        today_status = "⚠️ 未执行"
        time_info = ""
        reward_text = ""

    markdown_content = f"""### 📅 龙湖签到状态通知

📌 **今日打卡状态**: {today_status}{time_info}{reward_text}

📊 **本月统计**
- 累积天数：{total_days} 天
- 成功天数：{success_days} 天

---
⏰ 通知时间: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
"""

    try:
        timestamp, sign = generate_dingtalk_sign()
        webhook_url = f"{DINGTALK_WEBHOOK}?access_token={DINGTALK_ACCESS_TOKEN}&timestamp={timestamp}&sign={sign}"

        payload = {
            "msgtype": "markdown",
            "markdown": {
                "title": "龙湖签到状态",
                "text": markdown_content
            }
        }

        headers = {"Content-Type": "application/json"}
        req = urllib.request.Request(webhook_url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=15) as resp:
            result = json.loads(resp.read())

        if result.get("errcode") == 0:
            log.info("钉钉状态通知发送成功")
        else:
            log.warning(f"钉钉状态通知发送失败: {result}")

    except Exception as e:
        log.error(f"发送钉钉状态通知异常: {e}")


# ────────────────────────── 工具函数 ──────────────────────────
def _build_headers(token=None, cookie=None) -> dict:
    """组装完整请求头，使用文件顶部 TOKEN/COOKIE 作为默认值。"""
    token = TOKEN if token is None else token
    cookie = COOKIE if cookie is None else cookie
    headers = dict(DEFAULT_HEADERS)
    headers["token"] = token
    headers["X-LF-UserToken"] = token
    if cookie:
        headers["Cookie"] = cookie
    return headers


def load_har_config(path):
    """仅导入目标站点最近一次成功签到的参数，忽略 OPTIONS 和其他接口。"""
    global TOKEN, COOKIE, ACTIVITY_NO, BODY
    with open(path, encoding="utf-8-sig") as f:
        entries = json.load(f)["log"]["entries"]
    candidates = []
    for entry in entries:
        request = entry.get("request", {})
        url = urllib.parse.urlsplit(request.get("url", ""))
        if (request.get("method") != "POST" or url.scheme != "https"
                or url.netloc != "gw2c-hw-open.longfor.com" or url.path != CLOCK_PATH):
            continue
        content = entry.get("response", {}).get("content", {})
        try:
            raw = content.get("text", "")
            if content.get("encoding") == "base64":
                raw = base64.b64decode(raw)
            if json.loads(raw).get("code") == "0000":
                candidates.append(entry)
        except (ValueError, TypeError):
            continue
    if not candidates:
        raise ValueError("HAR 中没有目标站点成功签到的 POST 请求")
    entry = max(candidates, key=lambda e: e.get("startedDateTime", ""))
    request = entry["request"]
    headers = {h["name"].lower(): h["value"] for h in request["headers"]}
    token = headers.get("x-lf-usertoken")
    risk_token = headers.get("x-lf-dxrisk-token")
    activity = json.loads(request["postData"]["text"]).get("activity_no")
    if not token or not risk_token or not activity:
        raise ValueError("HAR 签到请求缺少登录凭证、风控凭证或活动编号")
    if headers.get("token", token) != token:
        raise ValueError("HAR 中 token 与 X-LF-UserToken 不一致")
    TOKEN, COOKIE, ACTIVITY_NO = token, headers.get("cookie", ""), activity
    BODY = json.dumps({"activity_no": activity}).encode("utf-8")
    for name in ("User-Agent", "X-LF-Bu-Code", "X-LF-Channel", "X-GAIA-API-KEY",
                 "X-LF-DXRisk-Captcha-Token", "X-LF-DXRisk-Source", "X-LF-DXRisk-Token",
                 "Origin", "Referer"):
        DEFAULT_HEADERS.pop(name, None)
        if name.lower() in headers:
            DEFAULT_HEADERS[name] = headers[name.lower()]
    log.info("已从 HAR 加载成功签到参数（凭证不输出）")


def _decode_response(resp):
    raw = resp.read()
    encoding = resp.headers.get("Content-Encoding", "").lower().strip()
    if encoding == "gzip" or raw.startswith(b"\x1f\x8b"):
        raw = gzip.decompress(raw)
    elif encoding == "deflate":
        try:
            raw = zlib.decompress(raw)
        except zlib.error:
            raw = zlib.decompress(raw, -zlib.MAX_WBITS)
    elif encoding and encoding != "identity":
        raise ValueError(f"不支持的响应压缩格式: {encoding}")
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise ValueError("接口返回的 JSON 不是对象")
    return result


def import_risk_http_config(har_path, config_path=None):
    """保存成功设备采集请求的 Param；以后用 HTTP 获取新 token，无需反复读取 HAR。"""
    with open(har_path, encoding="utf-8-sig") as f:
        entries = json.load(f)["log"]["entries"]
    candidates = []
    for entry in entries:
        request = entry.get("request", {})
        if (request.get("method") != "GET"
                or urllib.parse.urlsplit(request.get("url", "")).geturl() != RISK_HTTP_URL):
            continue
        headers = {h["name"].lower(): h["value"] for h in request.get("headers", [])}
        content = entry.get("response", {}).get("content", {})
        try:
            raw = content.get("text", "")
            if content.get("encoding") == "base64":
                raw = base64.b64decode(raw)
            response = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if response.get("status") == 2 and response.get("data") and headers.get("param"):
            candidates.append((entry.get("startedDateTime", ""), headers))
    if not candidates:
        raise ValueError("HAR 中没有成功的设备采集 GET /udid/c1 请求")
    _, headers = max(candidates, key=lambda item: item[0])
    # 不保存登录 token、账号资料或全量 HAR，只保存该设备采集请求所需字段。
    selected = {k: headers[k] for k in ("param", "user-agent", "origin", "referer") if k in headers}
    path = config_path or RISK_HTTP_CONFIG_FILE
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "headers": selected}, f, ensure_ascii=False, indent=2)
    log.info("已保存 HTTP 风控刷新配置（设备参数不输出）")


def refresh_risk_token(config_path=None):
    """重放服务端已接受的设备采集报文，返回服务端新签发的 token。

    Param 暂为抓包中的原始采集报文；不伪造设备信息、不计算自定义 token。
    该报文未来可能被服务端拒绝；拒绝时明确失败，不把旧值当作刷新成功。
    """
    with open(config_path or RISK_HTTP_CONFIG_FILE, encoding="utf-8") as f:
        config = json.load(f)
    if config.get("version") != 1 or not isinstance(config.get("headers"), dict):
        raise ValueError("HTTP 风控刷新配置格式错误")
    headers = {k: v for k, v in config["headers"].items()
               if k in ("param", "user-agent", "origin", "referer")}
    if not headers.get("param"):
        raise ValueError("HTTP 风控刷新配置缺少 Param")
    headers.update({"Accept": "application/json", "Accept-Encoding": "gzip, deflate"})
    request = urllib.request.Request(RISK_HTTP_URL, headers=headers, method="GET")
    with urllib.request.urlopen(request, timeout=15) as response:
        result = _decode_response(response)
    token = result.get("data")
    if result.get("status") != 2 or not isinstance(token, str) or len(token) != 40:
        raise RuntimeError(f"HTTP 风控刷新失败: status={result.get('status')}, msg={result.get('msg')}")
    log.info("设备采集接口取得 %s 位 token（值不输出）；签到接口是否接受仍需校验", len(token))
    return token


def _curl_request(url: str, headers: dict, body: bytes) -> dict:
    """用系统 TLS 栈发一次请求，凭证和请求体均经 stdin 传入。"""
    curl = shutil.which("curl")
    if not curl:
        raise urllib.error.URLError("Python 连接失败，且系统没有可用的 curl")
    config = ["url = " + json.dumps(url), 'request = "POST"']
    for key, value in headers.items():
        if any(c in str(key) + str(value) for c in "\r\n"):
            raise ValueError("请求头不能包含换行符")
        config.append("header = " + json.dumps(f"{key}: {value}", ensure_ascii=False))
    config.append("data = " + json.dumps(body.decode("utf-8"), ensure_ascii=False))
    command = [curl, "--silent", "--show-error", "--compressed", "--connect-timeout", "8",
               "--max-time", "25", "--config", "-", "--write-out", "\n%{http_code}"]
    try:
        response = subprocess.run(command, input="\n".join(config) + "\n", text=True,
                                  capture_output=True, timeout=30)
    except subprocess.TimeoutExpired as error:
        raise urllib.error.URLError("curl 请求超时，提交结果需查询确认") from error
    if response.returncode:
        # stderr 可能包含 URL/凭证，不原样打印。
        raise urllib.error.URLError(f"curl 连接失败（退出码 {response.returncode}）")
    raw, separator, status = response.stdout.rpartition("\n")
    if not separator or not status.isdigit():
        raise ValueError("curl 响应缺少 HTTP 状态")
    if not 200 <= int(status) < 300:
        raise urllib.error.HTTPError(url, int(status), "curl HTTP 请求失败", {}, None)
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise ValueError("接口返回的 JSON 不是对象")
    return result


def _request(url: str, headers: dict, body: bytes, attempts=1) -> dict:
    """只对调用方确认可重试的查询重试；签到写请求默认仅发送一次。"""
    host = urllib.parse.urlsplit(url).netloc
    if host in CURL_HOSTS:
        return _curl_request(url, headers, body)
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return _decode_response(resp)
        except urllib.error.HTTPError as e:
            log.error("HTTP %s %s", e.code, e.reason)
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if attempt + 1 == attempts:
                if attempts > 1:
                    log.warning("Python 查询连接连续失败，尝试系统 curl（保持证书校验）")
                    result = _curl_request(url, headers, body)
                    CURL_HOSTS.add(host)
                    return result
                raise
            log.warning("查询连接中断，稍后重试 (%s/%s): %s", attempt + 1, attempts, _short_error(e))
            time.sleep(attempt + 1)


def api_error_message(result):
    code = str(result.get("code", ""))
    message = result.get("message") or "未知错误"
    if code in ("8040012", "8040016"):
        return (f"code={code}: APP 风控验证未通过（接口提示：{message}）。"
                "请在龙湖 APP 会员签到页完成验证，再用 --har 导入该次成功签到抓包；"
                "普通网络重试或仅刷新设备 token 无法证明验证已通过")
    if code == "801810":
        return (f"code={code}: {message}。请核对 APP 当前活动与风控参数，"
                "在 APP 中完成可能出现的图形验证后，用 --har 加载新的成功签到抓包")
    return f"code={code}: {message}"


def _require_success(result):
    if result.get("code") != "0000":
        raise RuntimeError(f"接口失败 {api_error_message(result)}")


def _reward_text(rewards):
    # 抓包规则：每日 5 成长值为 20，连签 7 天 3 珑珠为 10。
    names = {10: "珑珠", 20: "成长值"}
    return " ".join(f"{names.get(r.get('reward_type'), r.get('reward_type'))}+{r.get('reward_num')}"
                    for r in rewards)


def server_signed_today(result):
    data = result.get("data") or {}
    now = datetime.now(timezone(timedelta(hours=8)))
    if data.get("current_date_time"):
        now = datetime.fromtimestamp(int(data["current_date_time"]) / 1000,
                                     timezone(timedelta(hours=8)))
    for day in data.get("seven_days_signs", []):
        if (str(day.get("sign_year")), str(day.get("sign_month")), str(day.get("sign_day"))) == (
                str(now.year), str(now.month), str(now.day)):
            return str(day.get("sign_status")) == "20"
    raise ValueError("签到日历缺少服务端当天状态，停止签到以避免重复请求")


# ────────────────────────── 业务逻辑 ──────────────────────────
def check_sign_status(headers: dict) -> dict:
    """查询当前签到状态及周期奖励信息。"""
    url = f"{BASE_URL}{PAGE_INFO_PATH}"
    log.info("查询签到状态...")
    result = _request(url, headers, BODY, attempts=3)
    code = result.get("code")
    if code != "0000":
        log.warning(f"查询签到状态返回异常: code={code}, msg={result.get('message')}")
    else:
        data = result.get("data", {})
        task_name = data.get("task_name", "")
        sign_again = data.get("sign_again_num", "")
        log.info(f"任务名称: {task_name}")
        log.info(f"接口 sign_again_num: {sign_again}（不作为今日是否已签的依据）")

        seven_days = data.get("seven_days_signs", [])
        if seven_days:
            log.info("本周签到日历 (sign_status: 10=未签, 20=已签):")
            for day in seven_days:
                y, m, d = day.get("sign_year", "?"), day.get("sign_month", "?"), day.get("sign_day", "?")
                status = day.get("sign_status", "?")
                status_str = "已签" if status == 20 else "未签"
                log.info(f"  {y}-{m:02d}-{d:02d}  {status_str}")
    return result


def do_clock(headers: dict) -> tuple:
    """执行签到打卡。"""
    url = f"{BASE_URL}{CLOCK_PATH}"
    log.info("执行签到打卡...")
    result = _request(url, headers, BODY)
    code = result.get("code")
    reward_text = ""
    if code != "0000":
        log.warning("签到返回异常: %s", api_error_message(result))
    else:
        data = result.get("data", {})
        is_popup = data.get("is_popup", 0)
        reward_info_list = data.get("reward_info", [])
        log.info(f"签到成功! is_popup={is_popup}")
        for r in reward_info_list:
            rtype = r.get("reward_type")
            rnum = r.get("reward_num")
            type_map = {10: "珑珠", 20: "成长值"}
            rtype_name = type_map.get(rtype, str(rtype))
            log.info(f"  获得 {rtype_name} +{rnum}")
            reward_text += f"{rtype_name}+{rnum} "
    return result, code == "0000", reward_text.strip()


def main():
    parser = argparse.ArgumentParser(description="龙湖 APP 自动签到")
    parser.add_argument(
        "--token",
        default=None,
        help="用户 token（不传则使用文件顶部的 TOKEN 变量）",
    )
    parser.add_argument(
        "--cookie",
        default=None,
        help="Cookie 字符串（不传则使用文件顶部的 COOKIE 变量）",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="仅查询签到状态，不执行签到",
    )
    parser.add_argument(
        "--risk-token",
        default=None,
        help="X-LF-DXRisk-Token 值（如风控拦截则需从新抓包获取）",
    )
    parser.add_argument("--har", help="从成功签到 HAR 加载登录、Cookie、风控与活动参数")
    parser.add_argument("--captcha-token", help="手动验证后获得的 X-LF-DXRisk-Captcha-Token；需与同次风险参数匹配，优先使用 --har")
    parser.add_argument("--no-notify", action="store_true", help="不发送钉钉通知；正常运行仍会签到和写记录")
    parser.add_argument("--http-risk", action="store_true", help="实验选项：使用本地设备采集报文获取并替换风控 token，不代表能完成 APP 验证")
    operation = parser.add_mutually_exclusive_group()
    operation.add_argument("--import-risk-har", metavar="PATH", help="一次性保存 HAR 中的 HTTP 风控刷新请求后退出")
    operation.add_argument("--refresh-risk", action="store_true", help="仅测试 HTTP 刷新风控 token，不签到、不通知")
    args = parser.parse_args()

    def notify():
        if not args.no_notify:
            send_dingtalk_summary()

    if args.import_risk_har or args.refresh_risk:
        try:
            if args.import_risk_har:
                import_risk_http_config(args.import_risk_har)
            else:
                refresh_risk_token()
            return 0
        except Exception as e:
            log.error("HTTP 风控配置/刷新失败: %s", _short_error(e))
            return 1

    if args.har:
        try:
            load_har_config(args.har)
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.error("加载 HAR 失败: %s", _short_error(e))
            return 1

    if not ((args.token or TOKEN) and ACTIVITY_NO and DEFAULT_HEADERS.get("X-GAIA-API-KEY")):
        log.error("请按 README.md 填写 TOKEN、ACTIVITY_NO 和 X-GAIA-API-KEY，或使用 --har")
        return 1
    if (not args.check_only and not args.risk_token
            and not DEFAULT_HEADERS.get("X-LF-DXRisk-Token")
            and not (args.http_risk and os.path.exists(RISK_HTTP_CONFIG_FILE))):
        log.error("请配置自己的 APP 风控 token 或使用 --har；HTTP 刷新需显式指定 --http-risk")
        return 1

    headers = _build_headers(args.token, args.cookie)
    if args.risk_token:
        headers["X-LF-DXRisk-Token"] = args.risk_token
    if args.captcha_token is not None:
        if args.captcha_token:
            headers["X-LF-DXRisk-Captcha-Token"] = args.captcha_token
        else:
            headers.pop("X-LF-DXRisk-Captcha-Token", None)

    try:
        result = check_sign_status(headers)
        _require_success(result)
        signed = server_signed_today(result)
        log.info("服务端今日签到状态: %s", "已签" if signed else "未签")
        if args.check_only:
            return 0

        if signed:
            # APP 手动签到后，本地失败记录也应以服务端结果为准。
            update_record(True, reward_info=_reward_text(
                (result.get("data") or {}).get("day_received_rewards", [])))
            log.info("服务端确认今日已签，跳过打卡")
            notify()
            return 0

        # HAR 的风险 token、验证码 token、来源和设备头属于同一上下文。
        # 本地旧采集配置不得覆盖用户刚导入的成功签到参数。
        if (args.http_risk and not args.risk_token and not args.har
                and args.captcha_token is None):
            headers["X-LF-DXRisk-Token"] = refresh_risk_token()

        time.sleep(1)
        exec_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        clock_confirmed = False
        try:
            result, success, reward_text = do_clock(headers)
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            # 写请求连接中断时可能已经到账，只查询确认，不盲目重发。
            confirmation = check_sign_status(headers)
            _require_success(confirmation)
            if not server_signed_today(confirmation):
                raise
            success = True
            clock_confirmed = True
            reward_text = _reward_text((confirmation.get("data") or {}).get("day_received_rewards", []))
            log.info("签到连接中断，但服务端查询确认今日已签")

        if success and not clock_confirmed:
            # code=0000（尤其 is_popup=0）不能单独证明新的一天已经签到。
            confirmation = check_sign_status(headers)
            _require_success(confirmation)
            if not server_signed_today(confirmation):
                raise RuntimeError("签到接口返回成功，但服务端日历仍未签，不能记录为成功")

        if not success:
            error_msg = api_error_message(result)
            log.warning("签到失败: %s", error_msg)
            update_record(False, exec_time, error_msg=error_msg)
        else:
            update_record(True, exec_time, reward_info=reward_text)
        notify()
        return 0 if success else 1

    except Exception as e:
        error_detail = traceback.format_exc()
        log.error(f"签到失败: {e}")
        print(error_detail)
        if not args.check_only:
            update_record(False, error_msg=_short_error(e))
            notify()
        return 1


if __name__ == "__main__":
    sys.exit(main())
