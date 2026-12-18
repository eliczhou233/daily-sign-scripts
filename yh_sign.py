#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""
余杭人才签到自动化脚本
每天执行一次进行自动签到
- 若当天已成功签到，则跳过签到，直接发送统计通知
- 日志保存在脚本同目录下的 yh_sign.log
- 签到记录保存在 sign_record.json，用于统计和去重
- 钉钉通知包含：今日打卡状态、打卡时间（若成功）、本月执行/成功天数
"""

import json
import requests
import time
import hmac
import hashlib
import base64
import urllib.parse
from datetime import datetime, date
import os
import argparse
import re
import shutil
import subprocess

# ============================================================
# 配置区：空字符串为待填配置，字段来源见 README.md
# ============================================================
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

# 余杭人才平台
TOKEN = ""
APP_ID = ""

# 钉钉机器人（不需要通知时可留空）
DINGTALK_WEBHOOK = "https://oapi.dingtalk.com/robot/send"
DINGTALK_ACCESS_TOKEN = ""
DINGTALK_SECRET = ""

# 文件路径：留空时自动使用脚本同目录下的默认日志文件
LOG_FILE = ""
LOG_FILE = LOG_FILE or os.path.join(SCRIPT_DIR, "yh_sign.log")
RECORD_FILE = os.path.join(SCRIPT_DIR, "sign_record.json")

# 通用请求头
COMMON_HEADERS = {
    "Accept": "*/*",
    "Accept-Language": "zh-CN,zh-Hans;q=0.9",
    "Accept-Encoding": "gzip, deflate",
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 smkH5ContainerSDK/2.1.2 smkVersion/6.8.4",
    "Connection": "keep-alive",
}
SESSION = requests.Session()
REQUEST_TIMEOUT = (8, 20)
CURL_HOSTS = set()
# 2026-12 实测：同一换取凭证请求，Python 返回 405，系统 curl 正常。
# 定时任务的旧 Python TLS 栈也会导致钉钉握手失败，优先使用系统 curl。
PREFERRED_CURL_HOSTS = frozenset({
    "open.iconntech.com", "yhrcm.zzb.hzyuhang.cn", "oapi.dingtalk.com",
})


def redact(message):
    """避免网络异常中的通知 URL 或凭证进入日志、记录文件。"""
    message = str(message)
    for value in (TOKEN, DINGTALK_ACCESS_TOKEN, DINGTALK_SECRET):
        if value:
            message = message.replace(value, "<redacted>")
    return re.sub(r"(?i)([?&](?:access_token|token|sign)=)[^&\s'\"]+",
                  r"\1<redacted>", message)


def curl_post_json(url, headers, payload):
    """用系统 curl 发送一次请求，保持证书校验，不自动重放提交。"""
    curl = shutil.which("curl")
    if not curl:
        raise RuntimeError("Python 网络请求失败，且未找到备用 curl")
    command = [curl, "--disable", "--silent", "--show-error", "--compressed",
               "--connect-timeout", "8", "--max-time", "30",
               "--write-out", "\n%{http_code}", "--config", "-"]
    # URL 中的钉钉凭证、请求头和正文全部经 stdin 传递，避免泄露到进程列表。
    quote = lambda value: json.dumps(value, ensure_ascii=False)
    config = [f"url = {quote(url)}"]
    for key, value in headers.items():
        config.append(f"header = {quote(f'{key}: {value}')}")
    config.append(f"data-binary = {quote(json.dumps(payload, ensure_ascii=False))}")
    result = subprocess.run(command, input="\n".join(config) + "\n", encoding="utf-8",
                            capture_output=True, timeout=35)
    if result.returncode:
        raise RuntimeError(f"curl 请求失败（退出码 {result.returncode}）: {redact(result.stderr.strip())}")
    body, _, status = result.stdout.rpartition("\n")
    if not status.isdigit() or not 200 <= int(status) < 300:
        raise RuntimeError(f"服务端 HTTP 状态异常: {status}")
    data = json.loads(body)
    if not isinstance(data, dict):
        raise ValueError("服务端未返回 JSON 对象")
    return data


def post_json(url, headers, payload, retry_safe=False):
    """仅对查询/换取凭证重试；签到提交和通知禁止盲目重放。"""
    host = urllib.parse.urlsplit(url).hostname
    if host in CURL_HOSTS or (host in PREFERRED_CURL_HOSTS and shutil.which("curl")):
        return curl_post_json(url, headers, payload)
    attempts = 3 if retry_safe else 1
    for attempt in range(attempts):
        try:
            response = SESSION.post(url, headers=headers, json=payload,
                                    timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
            result = response.json()
            if not isinstance(result, dict):
                raise ValueError("服务端未返回 JSON 对象")
            return result
        except (requests.ConnectionError, requests.Timeout):
            if not retry_safe:
                raise
            if attempt + 1 == attempts:
                log("Python 网络请求连续失败，尝试系统 curl")
                result = curl_post_json(url, headers, payload)
                CURL_HOSTS.add(host)
                return result
            log(f"网络连接失败，准备第 {attempt + 2}/{attempts} 次尝试")
            time.sleep(attempt + 1)


def platform_headers():
    return {
        **COMMON_HEADERS,
        "Content-Type": "application/json;charset=UTF-8",
        "Origin": "https://yhrcm.zzb.hzyuhang.cn",
        "Referer": "https://yhrcm.zzb.hzyuhang.cn/yhtalentcard/yhtalentcard/index.html",
        "sendChl": "hzsmk.h5",
        "sendClient": "hellohzsmk",
    }


def response_error(result):
    return result.get("msg") or result.get("message") or result.get("respDesc") or str(result)


def log(message):
    """打印带时间戳的日志并写入文件"""
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    log_msg = f"[{timestamp}] {redact(message)}"
    print(log_msg)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(log_msg + "\n")
    except Exception:
        pass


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


def get_today_status():
    """获取今日签到状态：None（未执行）、True（成功）、False（失败）"""
    record = load_record()
    today_str = date.today().strftime("%Y-%m-%d")
    year_month = date.today().strftime("%Y-%m")
    return record.get(year_month, {}).get(today_str, None)


def get_monthly_stats():
    """获取本月累计执行天数和成功天数"""
    record = load_record()
    today = date.today()
    year_month = today.strftime("%Y-%m")

    month_records = record.get(year_month, {})
    total_days = len(month_records)
    success_days = sum(1 for v in month_records.values() if isinstance(v, dict) and v.get("status") is True)

    return total_days, success_days


def update_record(success, timestamp=None, error_msg=None, outcome=None, note=None):
    """更新今日签到记录，可选记录成功时间和错误信息"""
    record = load_record()
    today_str = date.today().strftime("%Y-%m-%d")
    year_month = date.today().strftime("%Y-%m")

    # 当天已成功签到，不重复记录
    if year_month in record and today_str in record[year_month]:
        existing = record[year_month][today_str]
        if isinstance(existing, dict) and existing.get("status") is True:
            log("当天已成功签到，跳过重复记录")
            return

    if year_month not in record:
        record[year_month] = {}

    entry = {
        "status": success,
        "time": timestamp or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    }
    if error_msg:
        entry["error"] = redact(error_msg)
    if outcome:
        entry["outcome"] = outcome
    if note:
        entry["note"] = redact(note)

    record[year_month][today_str] = entry
    save_record(record)


def generate_dingtalk_sign():
    """生成钉钉机器人签名"""
    timestamp = str(round(time.time() * 1000))
    secret_enc = DINGTALK_SECRET.encode('utf-8')
    string_to_sign = '{}\n{}'.format(timestamp, DINGTALK_SECRET)
    string_to_sign_enc = string_to_sign.encode('utf-8')
    hmac_code = hmac.new(secret_enc, string_to_sign_enc, digestmod=hashlib.sha256).digest()
    sign = urllib.parse.quote_plus(base64.b64encode(hmac_code))
    return timestamp, sign


def send_dingtalk_summary():
    """发送包含今日状态和月度统计的钉钉通知"""
    if not DINGTALK_ACCESS_TOKEN or not DINGTALK_SECRET:
        log("钉钉配置为空，跳过状态通知")
        return

    record = load_record()
    today_str = date.today().strftime("%Y-%m-%d")
    year_month = date.today().strftime("%Y-%m")

    today_data = record.get(year_month, {}).get(today_str, {})
    status = today_data.get("status")
    exec_time = today_data.get("time", "未知")
    error_info = today_data.get("error")

    total_days, success_days = get_monthly_stats()

    if status is True:
        today_status = "✅ 成功"
        time_info = f"\n🕒 **打卡时间**: {exec_time}"
    elif today_data.get("outcome") == "ended":
        today_status = "⏸ 已结束或达上限，正常跳过"
        time_info = f"\n📌 **平台说明**: {today_data.get('note', '签到已结束')}"
    elif status is False:
        today_status = "❌ 失败"
        time_info = ""
        if error_info:
            time_info = f"\n⚠️ **失败原因**: {error_info}"
    else:
        today_status = "⚠️ 未执行"
        time_info = ""

    markdown_content = f"""### 📅 余杭人才签到状态通知

📌 **今日打卡状态**: {today_status}{time_info}

📊 **本月统计**  
- 执行天数：{total_days} 天  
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
                "title": "余杭人才签到状态",
                "text": markdown_content
            }
        }

        headers = {"Content-Type": "application/json"}
        result = post_json(webhook_url, headers, payload)

        if result.get("errcode") == 0:
            log("钉钉状态通知发送成功")
        else:
            log(f"钉钉状态通知发送失败: {result}")

    except Exception as e:
        log(f"发送钉钉状态通知异常: {e}")


def change_token():
    """请求1: 刷新渠道token"""
    url = "https://open.iconntech.com/unifyUser/changeToken"

    headers = {
        **COMMON_HEADERS,
        "Host": "open.iconntech.com",
        "Content-Type": "application/json",
        "Origin": "https://yhrcm.zzb.hzyuhang.cn",
        "Referer": "https://yhrcm.zzb.hzyuhang.cn/",
        "Sec-Fetch-Site": "cross-site",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Dest": "empty",
    }

    payload = {
        "appId": APP_ID,
        "token": TOKEN
    }

    masked_token = f"{TOKEN[:4]}***{TOKEN[-4:]}" if TOKEN else "未配置"
    log(f"正在刷新渠道token (使用固定token: {masked_token})...")
    result = post_json(url, headers, payload, retry_safe=True)

    if result.get("respCode") == "00":
        new_token = result.get("data")
        if not isinstance(new_token, str) or not new_token:
            return None, "渠道返回成功但缺少 token"
        log("渠道token刷新成功")
        return new_token, None
    else:
        error_desc = result.get("respDesc", str(result))
        log(f"渠道token刷新失败: {error_desc}")
        return None, error_desc


def get_unify_token(channel_token):
    """请求2: 获取平台token"""
    url = "https://yhrcm.zzb.hzyuhang.cn/smkbusper/front/app/home/getUnifyToken"

    headers = {
        **COMMON_HEADERS,
        "Host": "yhrcm.zzb.hzyuhang.cn",
        "Content-Type": "application/json;charset=UTF-8",
        "Origin": "https://yhrcm.zzb.hzyuhang.cn",
        "Referer": "https://yhrcm.zzb.hzyuhang.cn/yhtalentcard/yhtalentcard/index.html",
        "sendChl": "hzsmk.h5",
        "sendClient": "hellohzsmk",
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Dest": "empty",
    }

    payload = {
        "channelToken": channel_token,
        "channel": "smk_app"
    }

    log(f"正在获取平台token...")
    result = post_json(url, headers, payload, retry_safe=True)

    if result.get("code") == "PY0000":
        unify_token = (result.get("response") or {}).get("unifyToken")
        if not isinstance(unify_token, str) or not unify_token:
            return None, "平台返回成功但缺少 unifyToken"
        log("平台token获取成功")
        return unify_token, None
    else:
        error_desc = response_error(result)
        log(f"平台token获取失败: {error_desc}")
        return None, error_desc


def get_sign_status(access_token):
    """0=不可签，1=可签，2=已签，3=已结束/达上限，4=已签可额外阅读。"""
    result = post_json(
        "https://yhrcm.zzb.hzyuhang.cn/smkbusper/talent/1.0.0/getSignFlag",
        platform_headers(), {"accessToken": access_token}, retry_safe=True)
    if result.get("code") != "PY0000":
        raise RuntimeError(f"查询签到状态失败: {response_error(result)}")
    data = result.get("response") or {}
    flag = data.get("signFlag")
    if flag is None:
        raise ValueError("签到状态响应缺少 signFlag")
    return str(flag), data.get("message")


def sign(access_token):
    """先查状态、再提交，最后核验，避免将重复签到误记为失败。"""
    flag, message = get_sign_status(access_token)
    if flag == "3":
        # 活动资格状态不代表今天新增签到，不能计入成功天数。
        return None, message or "签到已结束或达到活动上限"
    if flag in ("2", "4"):
        log("服务端确认今日日常签到已完成，记为成功")
        if flag == "4":
            log("另有可选阅读签到机会，可在余杭人才码中查看指定文章领取")
        return True, "今日已签到"
    if flag != "1":
        return False, message or f"当前不可直接签到（signFlag={flag}）"

    log("正在执行签到...")
    try:
        result = post_json(
            "https://yhrcm.zzb.hzyuhang.cn/smkbusper/talent/1.0.0/sign",
            platform_headers(), {"accessToken": access_token})
    except (requests.RequestException, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        # 提交超时不代表服务端未处理，先核验，绝不直接重复提交。
        flag, _ = get_sign_status(access_token)
        if flag in ("2", "4"):
            log("签到响应异常，但服务端已确认签到成功")
            return True, "已通过服务端状态核验"
        return False, f"签到提交异常，服务端尚未确认成功: {redact(error)}"

    flag, _ = get_sign_status(access_token)
    if flag == "3" and result.get("code") == "PY0000":
        sign_num = (result.get("response") or {}).get("signNum")
        if isinstance(sign_num, (int, float)) and not isinstance(sign_num, bool) and sign_num > 0:
            log(f"本次签到成功，获得 e 点: {sign_num}；签到后已结束或达到活动上限")
            return True, sign_num
    if flag in ("2", "4"):
        sign_num = (result.get("response") or {}).get("signNum")
        if result.get("code") != "PY0000":
            log("签到接口未返回成功，但服务端确认今日日常签到已完成")
            return True, "已通过服务端状态核验"
        log(f"签到成功并已核验；本次获得 e 点: {sign_num if sign_num is not None else '未知'}")
        if flag == "4":
            log("日常签到已完成，另有可选阅读签到机会")
        return True, sign_num
    if result.get("code") != "PY0000":
        return False, response_error(result)
    return False, f"签到接口返回成功，但服务端状态尚未确认（signFlag={flag}）"


def main(notify=True):
    """主函数"""
    if not TOKEN or not APP_ID:
        log("请按 README.md 填写 changeToken 请求体中的 TOKEN 和 APP_ID")
        return False
    log("=" * 50)
    log("开始执行余杭人才签到")
    log("=" * 50)

    # 检查今日是否已执行
    today_status = get_today_status()
    if today_status is not None:
        if today_status.get("status") is True or today_status.get("outcome") == "ended":
            log("今日已签到成功或已确认活动结束，跳过签到请求")
            if notify:
                send_dingtalk_summary()
            return True
        else:
            log("检测到今日已执行但失败，重新尝试签到")

    success = False
    exec_time = None
    try:
        # 步骤1: 使用固定token刷新获取渠道token
        channel_token, channel_error = change_token()
        if not channel_token:
            error_msg = f"获取渠道token失败: {channel_error}"
            log(error_msg)
            update_record(False, error_msg=channel_error)
            if notify:
                send_dingtalk_summary()
            return False

        # 步骤2: 使用渠道token获取平台token
        unify_token, unify_error = get_unify_token(channel_token)
        if not unify_token:
            error_msg = f"获取平台token失败: {unify_error}"
            log(error_msg)
            update_record(False, error_msg=unify_error)
            if notify:
                send_dingtalk_summary()
            return False

        # 步骤3: 执行签到
        success, result = sign(unify_token)
        exec_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        log("=" * 50)
        if success is None:
            log(f"正常跳过签到: {result}")
        elif success:
            log("签到流程执行完成!")
        else:
            log(f"签到流程执行失败: {result}")
        log("=" * 50)

        sign_error = str(result) if success is False else None
        update_record(success, exec_time, error_msg=sign_error,
                      outcome="ended" if success is None else None,
                      note=str(result) if success is None else None)
        if notify:
            send_dingtalk_summary()
        return success is not False

    except Exception as e:
        log(f"签到过程发生异常: {e}")

        update_record(False, error_msg=str(e))
        if notify:
            send_dingtalk_summary()
        return False


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="余杭人才每日签到")
    parser.add_argument("--no-notify", action="store_true", help="仅签到和记录，不发送钉钉通知")
    args = parser.parse_args()
    raise SystemExit(0 if main(notify=not args.no_notify) else 1)
