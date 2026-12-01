"""从交易所及基金管理人的当日申购赎回清单核对一级市场份额。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal, InvalidOperation
from html import unescape
import json
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen


SSE = "https://www.sse.com.cn/disclosure/fund/etflist/detail.shtml?fundid="
GF = "https://www.gffunds.com.cn/proxy/pcflist/159941"
AMC = "https://accountquery.chinaamc.com/jgb/zszq/etfssqd/?type=new&fundcode=159655"
LIMITS = (
    ("基金累计", "CREATION_LIMIT", "当天累计可申购的基金份额上限"),
    ("基金净申购", "NET_CREATION_LIMIT", "当天净申购的基金份额上限"),
    ("单户累计", "CREATION_LIMIT_PER_ACCT", "单个证券账户当天累计可申购的基金份额上限"),
    ("单户净申购", "NET_CREATION_LIMIT_PER_ACCT", "单个证券账户当天净申购的基金份额上限"),
)


def read_pcf(url, referer, params=None):
    payload = urlencode(params).encode() if params is not None else None
    request = Request(url, data=payload, headers={"Referer": referer, "User-Agent": "Mozilla/5.0"})
    with urlopen(request, timeout=12) as response:
        return response.read()


def subscription(gate, limits, source, now):
    row = {"channel": "etf_primary", "source": source, "observedAt": now.isoformat(timespec="seconds")}
    if gate in ("否", "仅允许赎回", "不允许申购和赎回", "不允许申购赎回", "申购和赎回皆不允许"):
        return {**row, "status": "suspended"}
    if gate not in ("是", "允许申购和赎回", "允许申购赎回", "申购和赎回皆允许", "仅允许申购"):
        raise ValueError("申购许可字段未识别")
    caps = []
    for label, original in limits:
        value = str(original).strip().removesuffix("份").replace(",", "")
        if value in ("-", "不设上限", "无上限"):
            continue
        amount = Decimal(value)
        if not amount.is_finite() or amount < 0 or amount != amount.to_integral_value():
            raise ValueError("申购份额上限无效")
        caps.append(f"{label} {int(amount):,} 份")
    return {**row, "status": "limited", "limit": " / ".join(caps)} if caps else {**row, "status": "open"}


def current_subscription(code, now):
    day = now.date().isoformat()
    if code.startswith("5"):
        source = SSE + code
        url = "https://query.sse.com.cn/commonQuery.do?" + urlencode({
            "sqlId": "COMMON_SSE_CP_JJLB_ETFJJGK_GGSGSHQD_JBXX_C", "isPagination": "false", "FUNDID2": code})
        rows = json.loads(read_pcf(url, source))["result"]
        row = next((r for r in rows if r["TRADE_CODE"] == code and r["TRADING_DAY"] == day.replace("-", "")), None)
        if not row:
            return None
        limits = [(label, "-" if str(row[key]).strip() == "0" else row[key]) for label,key,_ in LIMITS]
        return subscription(row["CREATION_REDEMPTION"], limits, source, now)
    if code == "159655":
        data = json.loads(read_pcf("https://accountquery.chinaamc.com/front/front/out/etf/tradeList", AMC,
                                   {"fundCode": code, "queryDate": day, "instType": ""}))["data"]
        identity = {v["label"]: v["value"] for v in data["baseInfoContent"]}
        if data["secondDate"] != day or identity["基金代码"] != code:
            return None
        values = {v["label"]: v["value"] for v in data["secondContent"]}
        return subscription(values["是否开放申购"], [(label,values[key]) for label,_,key in LIMITS], AMC, now)
    if code == "159941":
        page = read_pcf(GF, GF).decode("utf-8")
        text = " ".join(unescape(re.sub(r"<[^>]+>", " ", page)).split())
        if not re.search(r"基金代码\s*：\s*159941\b", text) or day + "信息内容" not in text:
            return None
        block = text.split(day + "信息内容", 1)[1].split("成份股信息内容", 1)[0]
        def field(key):
            match = re.search(re.escape(key) + r"\s*：\s*([^\s]+)", block)
            if not match:
                raise ValueError(f"资料缺少{key}")
            return match[1]
        return subscription(field("是否开放申购"), [(label,field(key)) for label,_,key in LIMITS], GF, now)
    return None


def collect_subscriptions(symbols, previous, now):
    known = {}
    def collect(symbol):
        old = previous.get(symbol)
        same_day = None
        if isinstance(old, dict):
            try:
                timestamp = datetime.fromisoformat(old["observedAt"])
                age = (now - timestamp).total_seconds()
                if timestamp.date() == now.date() and age >= 0:
                    same_day = old
                    if age < 3600:
                        return symbol, old
            except (KeyError, TypeError, ValueError):
                pass
        try:
            return symbol, current_subscription(symbol[3:], now) or same_day
        except (OSError, KeyError, ValueError, TypeError, InvalidOperation):
            return symbol, same_day
    with ThreadPoolExecutor(max_workers=3) as pool:
        for symbol, observation in pool.map(collect, sorted(symbols)):
            if observation is not None:
                known[symbol] = observation
    return known
