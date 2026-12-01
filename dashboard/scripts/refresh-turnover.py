"""更新作战台的公开成交额快照。原始行情和计算结果只写入忽略目录。"""
import concurrent.futures
import datetime as dt
import math
import json
import re
import tempfile
import time
import sys
import subprocess
import threading
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from fund_subscriptions import collect_subscriptions

DASHBOARD = Path(__file__).resolve().parents[1]
ZONE = dt.timezone(dt.timedelta(hours=8))
DAY = dt.timedelta(days=1)


def open_url(url):
    for attempt in range(3):
        try:
            return urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=35)
        except (HTTPError, OSError) as error:
            if getattr(error, "code", None) == 404 or attempt == 2:
                raise
            time.sleep(1 + attempt)


def mainland(codes, end):
    params = {"code": ",".join(["zs_000001", *("cn_" + code for code in codes)]),
              "start": (end - 55 * DAY).strftime("%Y%m%d"), "end": end.strftime("%Y%m%d"),
              "stat": 0, "order": "D", "period": "d", "rt": "json"}
    url = "https://q.stock.sohu.com/hisHq?" + urlencode(params, safe=",")
    with open_url(url) as response:
        data = json.loads(response.read().decode("gb18030"))
    if not isinstance(data, list):
        raise ValueError("A 股接口未返回日线数组")
    series = {row["code"]: row["hq"] for row in data if row.get("status") == 0 and row.get("hq")}
    sessions = sorted({day[0] for day in series.get("zs_000001", [])}, reverse=True)[:20]
    if len(sessions) != 20:
        raise ValueError("A 股交易日历不足 20 日")
    result = {}
    for code in codes:
        days = {row[0]: row[8] for row in series.get("cn_" + code, [])}
        if all(str(days.get(day, "")).replace(".", "", 1).isdigit() for day in sessions):
            amount = sum(float(days[day]) * 10_000 for day in sessions) / 20
            result["CN:" + code] = {"amount": round(amount, 2), "currency": "CNY", "periodEnd": sessions[0], "source": url}
    return result


def hong_kong_day(day, codes):
    url = f"https://www.hkex.com.hk/eng/stat/smstat/dayquot/d{day:%y%m%d}e.htm"
    try:
        response = open_url(url)
    except HTTPError as error:
        if error.code == 404:
            return None
        raise
    values = {}
    last_code = max(codes)
    with response:
        lines = (line.decode("latin1").strip() for line in response)
        date_header = re.compile(rf"DATE:\s+0?{day.day} {day:%b %Y}\b", re.I)
        dated = False
        for line in lines:
            dated |= date_header.search(line) is not None
            if '<a name = "quotations">' in line:
                break
        if not dated:
            raise ValueError(f"港交所日报日期未核实 {day}")
        for line in lines:
            if '<a name' in line:
                break
            match = re.match(r"^[*\s]*(\d{1,5})\s+.*?\s+HKD\s+(.*)$", re.sub(r"<[^>]+>", "", line))
            if not match:
                continue
            code = match[1].zfill(5)
            if int(code) > int(last_code):
                break
            if code not in codes:
                continue
            if "TRADING SUSPENDED" in match[2]:
                values[code] = 0
            else:
                fields = re.sub(r"<[^>]+>", "", next(lines, "")).split()
                if len(fields) == 4:
                    amount = fields[-1].replace(",", "")
                    if amount.isdigit() or amount == "-":
                        values[code] = int(amount) if amount.isdigit() else 0
    if not values:
        raise ValueError(f"港交所日报未识别所需港元柜台 {day}")
    return day, values, url


def hong_kong(codes, end):
    sessions = []
    weekdays = [end - DAY * i for i in range(50) if (end - DAY * i).weekday() < 5]
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        for start in range(0, len(weekdays), 5):
            for row in pool.map(lambda day: hong_kong_day(day, codes), weekdays[start:start + 5]):
                if row:
                    sessions.append(row)
            if len(sessions) >= 20:
                break
    if len(sessions) < 20:
        raise ValueError("港股交易日历不足 20 日")
    sessions = sessions[:20]
    return {"HK:" + code: {"amount": round(sum(values[code] for _, values, _ in sessions) / 20, 2),
                           "currency": "HKD", "periodEnd": sessions[0][0].isoformat(), "source": sessions[0][2]}
            for code in codes if all(code in values for _, values, _ in sessions)}


def main():
    symbols = set()
    for market in ("cn-a", "hk"):
        pool = DASHBOARD.parent / "screening" / market / "value-quality/pool.json"
        symbols.update(c["symbol"] for c in json.loads(pool.read_text())["companies"])
    domestic = json.loads((DASHBOARD.parent / "research/markets/domestic-etf-catalog.json").read_text())
    qdii = json.loads((DASHBOARD.parent / "research/macro/us-broad-etf/qdii-catalog.json").read_text())
    symbols.update(fund["symbol"] for fund in domestic["crossAssetBenchmarks"] + qdii["etfs"])
    symbols.update(fund["symbol"] for funds in domestic["sectorEtfs"].values() for fund in funds)
    path = DASHBOARD / "public/market-turnover.json"
    saved = json.loads(path.read_text()) if path.exists() else {}
    previous = saved.get("turnover", {})
    fx = saved.get("hkdCny")
    now = dt.datetime.now(ZONE)
    cross_border = {fund["symbol"] for fund in domestic["crossAssetBenchmarks"]
                    if fund["category"] in ("hk_connect", "global_qdii")}
    cross_border.update(fund["symbol"] for fund in qdii["etfs"])
    subscriptions = collect_subscriptions(cross_border, saved.get("subscriptions", {}), now)
    end = now.date() - DAY  # always use completed trading sessions
    needed = {s for s in symbols if str(previous.get(s, {}).get("observedAt", ""))[:10] != now.date().isoformat()}
    if not fx or fx["observedAt"][:10] != now.date().isoformat():
        source = "https://open.er-api.com/v6/latest/HKD"
        try:
            with open_url(source) as response:
                data = json.load(response)
            if data["result"] == "success" and data["base_code"] == "HKD" and math.isfinite(data["rates"]["CNY"]) and data["rates"]["CNY"] > 0:
                fx = {"value": data["rates"]["CNY"], "source": source,
                      "observedAt": dt.datetime.fromtimestamp(data["time_last_update_unix"], ZONE).isoformat()}
        except (OSError, KeyError, TypeError, ValueError) as error:
            print(f"参考汇率暂缺：{error}", file=sys.stderr)
    if not needed and fx == saved.get("hkdCny") and subscriptions == saved.get("subscriptions"):
        return
    cn = sorted(symbol[3:] for symbol in needed if symbol.startswith("CN:"))
    hk = {symbol[3:] for symbol in needed if symbol.startswith("HK:")}
    result = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as workers:
        futures = [workers.submit(mainland, cn[i:i + 5], end) for i in range(0, len(cn), 5)]
        if hk:
            futures.append(workers.submit(hong_kong, hk, end))
        for future in concurrent.futures.as_completed(futures):
            try:
                result.update(future.result())
            except (OSError, ValueError) as error:
                print(f"数据源未完成：{getattr(error, 'url', '')} {error}", file=sys.stderr)
    if not result and not previous and not subscriptions and not fx:
        raise ValueError("未取得任何完整窗口，保留已有快照")
    rows = {symbol: {**data, "observedAt": now.isoformat(timespec="seconds")} for symbol, data in sorted(result.items())}
    for symbol in symbols - rows.keys():
        if symbol in previous:
            rows[symbol] = previous[symbol]
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as output:
        json.dump({"schemaVersion": 1, "turnover": rows, "hkdCny": fx, "subscriptions": subscriptions}, output, ensure_ascii=False)
    Path(output.name).replace(path)
    count = sum(row["observedAt"][:10] == now.date().isoformat() for row in rows.values())
    print(f"当日核验完整 20 日成交额 {count}/{len(symbols)}，一级申购 {len(subscriptions)}/{len(cross_border)}，快照 {path}", flush=True)


if __name__ == "__main__":
    if "--serve" in sys.argv:
        def refresh_while_open():
            while True:
                try:
                    main()
                except (ValueError, OSError) as error:
                    print(f"暂未完成成交额刷新：{error}", file=sys.stderr)
                time.sleep(3600)

        threading.Thread(target=refresh_while_open, daemon=True).start()
        server = subprocess.Popen(["vinext", "dev", *sys.argv[2:]], cwd=DASHBOARD)
        try:
            sys.exit(server.wait())
        except KeyboardInterrupt:
            server.terminate()
            server.wait()
    else:
        main()
