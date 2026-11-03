#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
龙湖APP - 每日幸运转转 自动抽奖脚本

使用方法:
  1. 首次使用前，用抓包工具获取 authtoken 和 acw_tc cookie
  2. 填入下方配置区
  3. 如果风控 token 失效（抽奖返回 862101），重新抓包更新 RISK_* 变量
  4. 每天运行: python3 tianjie_daily_task.py
  5. 只查询: python3 tianjie_daily_task.py --check-only
  6. 临时加载新抓包: python3 tianjie_daily_task.py --har /path/to/new.har
     --har 仅本次更新凭证；活动号和组件号始终从会员页实时获取。

流程:
  1. 查询会员页当前抽奖入口，再查询页面取得活动号和转盘组件号
  2. 校验活动有效期，查询每日任务和剩余机会
  3. 没有机会时领取每日免费机会，有机会时执行抽奖
  4. 发送钉钉通知（含本月统计）
"""

import argparse
import re
from http.cookies import SimpleCookie
import requests
import json
import time
import sys
import os
import hmac
import hashlib
import base64
import urllib.parse
from datetime import datetime, date, timezone, timedelta

# ============================================================
# 配置区：空字符串为待填配置，字段来源见 README.md
# ============================================================
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

AUTH_TOKEN = ""
ACW_TC_COOKIE = ""

# 每次运行从会员页动态获取，不能回退到历史活动。
COMPONENT_NO = ""
ACTIVITY_NO = ""

# API 基础地址
BASE_URL = "https://gw2c-hw-open.longfor.com/llt-gateway-prod/api/v1"


# 会员页公开配置是查询接口，虽然使用 POST，但不领取机会、不抽奖。
PAGE_CONFIG_PATH = "/supera/member/api/bff/pages/v1_29_0/publicApi/v1/pageConfig"
PAGE_CONFIG_HEADERS = {
    "x-gaia-api-key": "",
    "x-client-type": "app",
    "x-lf-api-version": "v1_29_0",
    "x-lf-bucode": "L00602",
    "x-lf-channel": "L0",
    "x-lf-app-version": "1.29.0",
    "content-type": "application/json",
    "x-lf-bundle-id": "com.longfor.supera",
    "x-lf-stage": "RELEASE",
    "user-agent": "com.longfor.supera/1.29.0 iOS/18.4.1"
}
LOTTERY_ENTRY_NAMES = {"会员页抽奖", "每日幸运转转", "幸运转盘", "每日幸运转盘"}

# 风控参数（如果抽奖返回 862101 风控错误，需从新抓包更新）
RISK_CAPTCHA_TOKEN = ""
RISK_SOURCE = "2"
RISK_TOKEN = ""

# 钉钉机器人（不需要通知时可留空）
DINGTALK_WEBHOOK = "https://oapi.dingtalk.com/robot/send"
DINGTALK_ACCESS_TOKEN = ""
DINGTALK_SECRET = ""

# 文件路径：留空时自动使用脚本同目录下的默认日志文件
LOG_FILE = ""
LOG_FILE = LOG_FILE or os.path.join(SCRIPT_DIR, "tianjie_daily_task.log")
RECORD_FILE = os.path.join(SCRIPT_DIR, "tianjie_daily_record.json")

import logging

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

SESSION = requests.Session()
# 定时任务容易继承已经失效的本机代理环境变量，直接请求更稳定。
SESSION.trust_env = False


HEADER_OVERRIDES = {}


# ============================================================
# 执行记录 & 统计
# ============================================================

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
    """加载执行记录"""
    if not os.path.exists(RECORD_FILE):
        return {}
    try:
        with open(RECORD_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_record(record):
    """保存执行记录"""
    try:
        with open(RECORD_FILE, "w", encoding="utf-8") as f:
            json.dump(record, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def get_today_status():
    """获取今日执行状态"""
    record = load_record()
    today_str = date.today().strftime("%Y-%m-%d")
    year_month = date.today().strftime("%Y-%m")
    return record.get(year_month, {}).get(today_str, None)


def get_monthly_stats():
    """获取本月累计执行天数和成功天数"""
    record = load_record()
    year_month = date.today().strftime("%Y-%m")
    month_records = record.get(year_month, {})
    total_days = len(month_records)
    success_days = sum(1 for v in month_records.values() if isinstance(v, dict) and v.get("status") is True)
    return total_days, success_days


def update_record(success, timestamp=None, error_msg=None, prize_info=None):
    """更新今日执行记录"""
    record = load_record()
    today_str = date.today().strftime("%Y-%m-%d")
    year_month = date.today().strftime("%Y-%m")

    # 当天已成功执行，不重复记录
    if year_month in record and today_str in record[year_month]:
        existing = record[year_month][today_str]
        if (isinstance(existing, dict) and existing.get("status") is True
                and existing.get("activity_no") == ACTIVITY_NO
                and existing.get("component_no") == COMPONENT_NO):
            log.info("当天已成功执行，跳过重复记录")
            return

    if year_month not in record:
        record[year_month] = {}

    entry = {
        "status": success,
        "activity_no": ACTIVITY_NO,
        "component_no": COMPONENT_NO,
        "time": timestamp or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    }
    if error_msg:
        entry["error"] = error_msg
    if prize_info:
        entry["prize"] = prize_info

    record[year_month][today_str] = entry
    save_record(record)


# ============================================================
# 钉钉通知
# ============================================================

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
    prize_info = today_data.get("prize")

    total_days, success_days = get_monthly_stats()

    if status is True:
        today_status = "✅ 成功"
        time_info = f"\n🕒 **执行时间**: {exec_time}"
        prize_text = ""
        if prize_info:
            prize_text = f"\n🎁 **抽奖结果**: {prize_info}"
    elif status is False:
        today_status = "❌ 失败"
        time_info = ""
        prize_text = ""
        if error_info:
            time_info = f"\n⚠️ **失败原因**: {error_info}"
    else:
        today_status = "⚠️ 未执行"
        time_info = ""
        prize_text = ""

    markdown_content = f"""### 📅 龙湖每日幸运转转通知

📌 **今日状态**: {today_status}{time_info}{prize_text}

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
                "title": "龙湖每日幸运转转",
                "text": markdown_content
            }
        }

        headers = {"Content-Type": "application/json"}
        req = SESSION.post(webhook_url, headers=headers, json=payload, timeout=15)
        result = req.json()

        if result.get("errcode") == 0:
            log.info("钉钉状态通知发送成功")
        else:
            log.warning(f"钉钉状态通知发送失败: {result}")

    except Exception as e:
        log.error(f"发送钉钉状态通知异常: {e}")


# ============================================================
# 请求 Headers 模板
# ============================================================
def get_headers():
    headers = {
        "Host": "gw2c-hw-open.longfor.com",
        "Accept": "application/json, text/plain, */*",
        "channel": "L0",
        "authtoken": AUTH_TOKEN,
        "x-gaia-api-key": "",
        "Content-Type": "application/json",
        "Origin": "https://llt.longfor.com",
        "Referer": "https://llt.longfor.com/",
        "bucode": "L00602",
        "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_4_1 like Mac OS X) "
                       "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 "
                       "&MAIAWebKit_iOS_com.longfor.supera_1.29.0_202609071056_Default_3.3.1.0",
        "Cookie": f"acw_tc={ACW_TC_COOKIE}",
        "X-LF-DXRisk-Source": RISK_SOURCE,
        "X-LF-DXRisk-Token": RISK_TOKEN,
    }
    if RISK_CAPTCHA_TOKEN:
        headers["X-LF-DXRisk-Captcha-Token"] = RISK_CAPTCHA_TOKEN
    headers.update(HEADER_OVERRIDES)
    return headers


def get_params():
    return {
        "component_no": COMPONENT_NO,
        "activity_no": ACTIVITY_NO,
    }


# ============================================================
# 核心函数
# ============================================================

class LotteryError(RuntimeError):
    """业务或响应异常，不能当作无机会/已完成。"""


def load_har_config(path):
    """选择目标站点最近一次成功抽奖的参数，不依赖 HAR 条目排列顺序。"""
    global AUTH_TOKEN, ACW_TC_COOKIE, COMPONENT_NO, ACTIVITY_NO
    global RISK_TOKEN, RISK_SOURCE, RISK_CAPTCHA_TOKEN
    with open(path, encoding="utf-8-sig") as f:
        entries = json.load(f)["log"]["entries"]
    candidates = []
    for entry in entries:
        request = entry.get("request", {})
        url = urllib.parse.urlsplit(request.get("url", ""))
        if (request.get("method") != "POST" or url.scheme != "https"
                or url.netloc != "gw2c-hw-open.longfor.com"
                or url.path != "/llt-gateway-prod/api/v1/activity/auth/lottery/click"):
            continue
        content = entry.get("response", {}).get("content", {})
        try:
            raw = content.get("text", "")
            if content.get("encoding") == "base64":
                raw = base64.b64decode(raw)
            if (entry["response"].get("status") == 200
                    and json.loads(raw).get("code") == "0000"):
                candidates.append(entry)
        except (ValueError, TypeError):
            continue
    if not candidates:
        raise LotteryError("HAR 中没有目标站点成功抽奖的 POST 请求")
    request = max(candidates, key=lambda e: e.get("startedDateTime", ""))["request"]
    headers = {h["name"].lower(): h["value"] for h in request["headers"]}
    body = json.loads(request["postData"]["text"])
    if not all((headers.get("authtoken"), headers.get("x-lf-dxrisk-token"),
                body.get("activity_no"), body.get("component_no"))):
        raise LotteryError("HAR 抽奖请求缺少登录/风控凭证或活动/组件编号")
    cookie = SimpleCookie()
    cookie.load(headers.get("cookie", ""))
    AUTH_TOKEN = headers["authtoken"]
    ACW_TC_COOKIE = cookie["acw_tc"].value if "acw_tc" in cookie else ""
    COMPONENT_NO, ACTIVITY_NO = body["component_no"], body["activity_no"]
    RISK_TOKEN = headers["x-lf-dxrisk-token"]
    RISK_SOURCE = headers.get("x-lf-dxrisk-source", "2")
    RISK_CAPTCHA_TOKEN = headers.get("x-lf-dxrisk-captcha-token", "")
    HEADER_OVERRIDES.clear()
    for name in ("User-Agent", "x-gaia-api-key", "bucode", "channel", "Origin", "Referer", "Cookie"):
        if name.lower() in headers:
            HEADER_OVERRIDES[name] = headers[name.lower()]
    log.info("已加载 HAR 成功抽奖参数（凭证不输出），活动: %s，组件: %s", ACTIVITY_NO, COMPONENT_NO)


def api_request(method, path, body=None, allowed_codes=(), *, params=None, headers=None):
    """写请求只发送一次；响应不明确时停止，避免重发抽奖。"""
    kwargs = {"headers": get_headers() if headers is None else headers, "timeout": 15}
    if method == "GET":
        kwargs["params"] = get_params() if params is None else params
    else:
        kwargs["json"] = body if body is not None else get_params()
    url = ("https://gw2c-hw-open.longfor.com" + path
           if path == PAGE_CONFIG_PATH else f"{BASE_URL}{path}")
    response = SESSION.request(method, url, **kwargs)
    response.raise_for_status()
    try:
        data = response.json()
    except ValueError as exc:
        raise LotteryError(f"{path}: 返回内容不是 JSON，执行结果未知，请先查询状态") from exc
    if not isinstance(data, dict):
        raise LotteryError(f"{path}: 响应格式异常")
    code = str(data.get("code", ""))
    if code != "0000" and code not in allowed_codes:
        hint = "；请更新 HAR 中的风控凭证" if code in ("862101", "862102") else ""
        raise LotteryError(f"{path}: [{code}] {data.get('message') or '未知错误'}{hint}")
    return data


def find_lottery_page(config):
    """只选择会员页明确标注的抽奖入口，多个不同入口时停止。"""
    candidates = set()

    def walk(node):
        if isinstance(node, dict):
            labels = (node.get("taskName"), node.get("content"), node.get("title"))
            if any(isinstance(label, str) and label.strip() in LOTTERY_ENTRY_NAMES for label in labels):
                url = urllib.parse.urlsplit(node.get("jumpUrl") or "")
                match = re.fullmatch(r"/(AP[A-Z0-9]+)/(P[A-Z0-9]+)/index\.html", url.path)
                if url.scheme != "https" or url.netloc != "llt.longfor.com" or not match:
                    raise LotteryError("会员页抽奖入口链接格式异常")
                candidates.add(match.groups())
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(config)
    if len(candidates) != 1:
        raise LotteryError("会员页未找到唯一的当前抽奖入口，停止执行；请检查入口配置")
    return candidates.pop()


def discover_activity():
    """每次查询会员页当前入口，再解析页面里的转盘组件，不使用历史 ID。"""
    global ACTIVITY_NO, COMPONENT_NO
    ACTIVITY_NO, COMPONENT_NO = "", ""
    config = api_request("POST", PAGE_CONFIG_PATH, {"pageCode": "L0mine"},
                         headers=PAGE_CONFIG_HEADERS).get("data")
    activity_no, page_no = find_lottery_page(config)
    page = api_request("GET", "/page/info", params={"activityNo": activity_no, "pageNo": page_no}).get("data")
    if not isinstance(page, dict) or page.get("activity_no") != activity_no:
        raise LotteryError("页面返回活动号与当前入口不一致")
    info = page.get("info")
    if isinstance(info, str):
        try:
            info = json.loads(info)
        except ValueError as exc:
            raise LotteryError("抽奖页面配置不是有效 JSON") from exc
    if not isinstance(info, dict) or not isinstance(info.get("list"), list):
        raise LotteryError("抽奖页面组件列表缺失")
    wheels = [item.get("data") for item in info["list"]
              if isinstance(item, dict) and item.get("comName") == "turntablecom"]
    if len(wheels) != 1 or not isinstance(wheels[0], dict):
        raise LotteryError("抽奖页面未找到唯一转盘组件")
    component_no = wheels[0].get("component_no")
    if not isinstance(component_no, str) or not re.fullmatch(r"C[A-Z0-9]+", component_no):
        raise LotteryError("转盘组件编号缺失或格式异常")
    if str(wheels[0].get("is_active")) != "1":
        raise LotteryError("当前页面转盘未启用")
    ACTIVITY_NO, COMPONENT_NO = activity_no, component_no
    log.info("已动态获取当前抽奖活动: %s，页面: %s，组件: %s", activity_no, page_no, component_no)
    return get_params()


def check_activity():
    data = api_request("GET", "/activity/common/component/info").get("data")
    if not isinstance(data, dict):
        raise LotteryError("活动信息缺失")
    try:
        start, end = int(data["start_time"]), int(data["end_time"])
    except (KeyError, TypeError, ValueError) as exc:
        raise LotteryError("活动起止时间缺失或格式异常") from exc
    now = time.time() * 1000
    if now < start:
        raise LotteryError("活动尚未开始")
    if now > end:
        raise LotteryError("会员页当前抽奖活动已结束，等待平台更新入口")
    if str(data.get("is_active")) != "1":
        raise LotteryError("活动当前不可用")
    log.info("活动有效期至 %s", datetime.fromtimestamp(end / 1000).strftime("%Y-%m-%d %H:%M:%S"))
    return data


def check_task_list():
    tasks = api_request("GET", "/activity/common/task/list").get("data")
    if not isinstance(tasks, list):
        raise LotteryError("任务列表格式异常")
    # type=10 是本次抓包中的每日免费任务，不能直接选列表第一项。
    matches = [t for t in tasks if isinstance(t, dict) and str(t.get("type")) == "10"]
    if len(matches) != 1 or str(matches[0].get("status")) not in ("10", "20"):
        raise LotteryError("无法唯一识别每日免费任务或领取状态异常")
    status = int(matches[0]["status"])
    log.info("每日免费任务: %s", "已领取" if status == 20 else "未领取")
    return status


def check_lottery_chance():
    data = api_request("GET", "/activity/auth/lottery/chance").get("data")
    chance = data.get("chance") if isinstance(data, dict) else None
    if isinstance(chance, bool) or not isinstance(chance, int) or chance < 0:
        raise LotteryError("抽奖机会缺失或格式异常")
    log.info("剩余抽奖机会: %s", chance)
    return chance


def claim_daily_chance():
    # APP 在领取前调用此检查；只校验资格，不消耗抽奖机会。
    api_request("POST", "/activity/auth/chance/check")
    result = api_request("POST", "/activity/auth/lottery/sign", allowed_codes=("863036",))
    log.info("%s", "今日已领取" if result["code"] == "863036" else "领取成功")


def format_lottery_result(prize):
    """未中奖也是一次已完成的抽奖，不能要求它带有奖品名称。"""
    if not isinstance(prize, dict):
        raise LotteryError("抽奖响应格式异常，结果未知，请勿直接重试")
    reward_type = prize.get("reward_type")
    if not isinstance(reward_type, bool) and reward_type in (0, "0"):
        return "未中奖（谢谢参与）"
    text = prize.get("prize_name") or prize.get("reward_name")
    if not isinstance(text, str) or not text.strip():
        raise LotteryError("抽奖响应缺少奖品信息，结果未知，请勿直接重试")
    if prize.get("reward_num") is not None:
        text += f" x{prize['reward_num']}"
    if prize.get("remark"):
        text += f" ({prize['remark']})"
    return text


def find_today_lottery_record():
    """查询当前活动的抽奖流水，只接受北京时间当天的记录。"""
    body = dict(get_params(), page_size=50, page_num=1)
    data = api_request("POST", "/activity/auth/lottery/lottery-record", body).get("data")
    entries = data.get("list") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise LotteryError("抽奖记录列表格式异常")
    china_tz = timezone(timedelta(hours=8))
    today = datetime.now(china_tz).date()
    matches = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        try:
            stamp = int(entry["lottery_time"])
            if datetime.fromtimestamp(stamp / 1000, china_tz).date() == today:
                matches.append((stamp, entry))
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            continue
    return max(matches, key=lambda item: item[0])[1] if matches else None


def do_lottery():
    body = dict(get_params(), batch_no="")
    prize = api_request("POST", "/activity/auth/lottery/click", body).get("data")
    try:
        text = format_lottery_result(prize)
    except LotteryError:
        # 响应无法解析时仅查询流水，不重复发送 click。
        entry = find_today_lottery_record()
        if entry is None:
            raise LotteryError("抽奖响应异常且未查到今日流水，结果未知，请勿直接重试")
        text = format_lottery_result(entry)
        log.info("已通过今日抽奖记录确认执行结果")
    log.info("抽奖结果: %s", text)
    return text


def main(argv=None):
    parser = argparse.ArgumentParser(description="龙湖 APP 每日幸运转转")
    parser.add_argument("--har", help="本次运行使用指定 HAR 中最近一次成功抽奖的参数")
    parser.add_argument("--check-only", action="store_true", help="查询会员页配置及抽奖状态，不领取、不抽奖、不改记录、不发通知")
    args = parser.parse_args(argv)
    log.info("龙湖APP - 每日幸运转转")
    try:
        if args.har:
            load_har_config(args.har)
        if not AUTH_TOKEN or not PAGE_CONFIG_HEADERS.get("x-gaia-api-key") or not get_headers().get("x-gaia-api-key"):
            raise LotteryError("请按 README.md 配置 AUTH_TOKEN 及会员页、转盘两个 X-GAIA-API-KEY")
        if not args.check_only and not RISK_TOKEN:
            raise LotteryError("请配置 RISK_TOKEN 或使用 --har 导入自己的成功抽奖请求")
        discover_activity()
        check_activity()
        # 以服务端为准：避免本地旧活动成功记录挡住新活动或未用机会。
        task_status = check_task_list()
        chance = check_lottery_chance()
        if args.check_only:
            return 0
        if chance == 0 and task_status == 10:
            claim_daily_chance()
            time.sleep(1)
            chance = check_lottery_chance()
            if chance == 0:
                raise LotteryError("领取后仍无抽奖机会，请查询 APP 状态")
        prize_info = None
        if chance > 0:
            time.sleep(1)
            prize_info = do_lottery()
        else:
            entry = find_today_lottery_record()
            if entry is None:
                raise LotteryError("机会已领取且无剩余机会，但未查到今日抽奖记录，无法确认完成")
            prize_info = format_lottery_result(entry)
            log.info("今日已抽奖，无需再次抽奖，结果: %s", prize_info)
        update_record(True, prize_info=prize_info)
        send_dingtalk_summary()
        return 0
    except Exception as exc:
        # 不输出可能包含 token/cookie 的完整请求或 traceback。
        if isinstance(exc, requests.exceptions.RequestException):
            error = "网络/HTTP 请求失败，执行结果可能未知，请先用 --check-only 查询；未自动重发"
        elif isinstance(exc, (LotteryError, ValueError, OSError, KeyError)):
            error = _short_error(exc, 250)
        else:
            error = f"执行异常: {type(exc).__name__}"
        log.error("%s", error)
        if not args.check_only:
            update_record(False, error_msg=error)
            send_dingtalk_summary()
        return 1


if __name__ == "__main__":
    sys.exit(main())
