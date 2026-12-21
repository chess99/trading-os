"""Exchange filing fetchers, title classifier, and liquidity fetcher (stdlib only)."""

from __future__ import annotations

import json
import os
import re
import statistics
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin
from urllib.request import Request, urlopen

from .vault import ResearchVault, _parse_ts

_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
_CACHE_LOCK = threading.Lock()
_UNKNOWN_FUTURE_TS = "9999-12-31T23:59:59+08:00"
_NOISE_RE = re.compile(
    r"摘要|英文|English|確認意見|确认意见|核查意見|核查意见|風險提示|风险提示|業績說明|业绩说明|審計報告|审计报告|回复|取消|聲明|声明"
)


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
        os.replace(tmp_name, path)
    except Exception:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def classify_filing_title(title: str) -> tuple[str, bool]:
    """Classify filing title into canonical doc_type and whether it is likely summary/noise."""
    text = title.strip()
    is_noise = bool(_NOISE_RE.search(text))
    if re.search(r"更正公告|[补補]充公告|澄清公告|更正說明|更正说明", text):
        return "correction", False
    # 港交所先发业绩公告，再发同一期间的完整报告。避免把董事会通知等当成财报。
    results = re.search(r"(中期|半年度|全年|年度)[业業][绩績]公告(?=$|[；;])", text)
    if results and not re.search(r"延[遲迟]|延期|董事[會会]|更正|澄清|[补補]充", text):
        return ("periodic_h1" if results[1] in {"中期", "半年度"} else "periodic_fy"), is_noise
    if re.search(r"第三季度[报報]告|三季[报報]|Third\s+Quarter", text, re.I):
        return "periodic_q3", is_noise
    if re.search(r"半年度[报報]告|中[报報]|中期[报報]告|Interim\s+Report|Half[- ]Year", text, re.I):
        return "periodic_h1", is_noise
    if re.search(r"第一季度[报報]告|一季[报報]|First\s+Quarter", text, re.I):
        return "periodic_q1", is_noise
    if re.search(r"年度[报報]告|年[报報]|Annual\s+Report", text, re.I):
        return "periodic_fy", is_noise
    if re.search(r"可[转轉]?[换換]股?(?:[债債]券|借款|[貸贷]款)", text):
        return "convertible_financing", is_noise
    if re.search(r"更正|修訂|修订|補充|补充", text):
        return "correction", False
    if re.search(r"分[红紅]|派息|[权權]益分派|股息|[红紅]利|Dividend", text, re.I):
        return "dividend_tax", is_noise
    if re.search(r"回[购購]|注[销銷]股份|[库庫]存股|Repurchase|Buyback", text, re.I):
        return "buyback_shares", is_noise
    if re.search(
        r"可[转轉][债債]|[转轉]股|回售|[赎贖]回|配股|定增|向特定[对對]象[发發]行|融資|融资",
        text,
        re.I,
    ):
        return "convertible_financing", is_noise
    if re.search(r"解禁|限售|[减減]持|增持|持股[变變][动動]", text, re.I):
        return "lockup_insider", is_noise
    if re.search(r"投[资資]者[关關]系|[调調]研|[业業][绩績][说說]明[会會]|[纪紀]要", text, re.I):
        return "ir_qa", False
    if re.search(
        r"[业業][绩績][预預]告|[业業][绩績]快[报報]|中[标標]|[签簽][约約]|合同|[产產]能|[扩擴][产產]|投[产產]",
        text,
        re.I,
    ):
        return "guidance_contract", False
    return "other", is_noise


def _http_get(
    url: str,
    *,
    data: bytes | None = None,
    headers: Mapping[str, str] | None = None,
    timeout: int = 20,
    retries: int = 3,
    max_bytes: int = 30_000_000,
) -> bytes:
    req_headers = {"User-Agent": _UA, **(dict(headers) if headers else {})}
    for attempt in range(retries):
        try:
            req = Request(url, data=data, headers=req_headers)
            with urlopen(req, timeout=timeout) as resp:
                length = int(resp.headers.get("Content-Length") or 0)
                if length > max_bytes:
                    raise ValueError(f"payload exceeds max_bytes ({length} > {max_bytes}): {url}")
                body = resp.read(max_bytes + 1)
                if len(body) > max_bytes:
                    raise ValueError(f"payload exceeds max_bytes: {url}")
                return body
        except (OSError, HTTPError, URLError):
            if attempt == retries - 1:
                raise
            time.sleep(0.8 * (attempt + 1))
    raise RuntimeError("unreachable")


class CninfoFetcher:
    """CNINFO announcement catalog fetcher with local orgId map caching."""

    LIST_URL = "https://www.cninfo.com.cn/new/data/szse_stock.json"
    QUERY_URL = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
    HEADERS = {"Referer": "https://www.cninfo.com.cn/"}

    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def org_map(self) -> dict[str, str]:
        cache_file = self.cache_dir / "cninfo_org_map.json"
        with _CACHE_LOCK:
            if cache_file.is_file():
                return json.loads(cache_file.read_text(encoding="utf-8"))
            raw = json.loads(_http_get(self.LIST_URL, headers=self.HEADERS).decode("utf-8"))
            mapping = {
                item["code"]: item["orgId"] for item in raw.get("stockList", []) if "code" in item
            }
            _atomic_write_json(cache_file, mapping)
            return mapping

    def fetch_catalog(
        self,
        code: str,
        *,
        start_date: str,
        end_date: str,
        category: str = "",
        max_pages: int = 10,
    ) -> list[dict[str, Any]]:
        orgs = self.org_map()
        org_id = orgs.get(code)
        if not org_id:
            return []
        column = "sse" if code.startswith("6") else "szse"
        rows: list[dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            params = {
                "pageNum": page,
                "pageSize": 30,
                "tabName": "fulltext",
                "column": column,
                "plate": "",
                "stock": f"{code},{org_id}",
                "searchkey": "",
                "secid": "",
                "category": category,
                "seDate": f"{start_date}~{end_date}",
                "trade": "",
                "sortName": "",
                "sortType": "",
                "isHLtitle": "true",
            }
            payload = json.loads(
                _http_get(
                    self.QUERY_URL,
                    data=urlencode(params).encode("utf-8"),
                    headers=self.HEADERS,
                ).decode("utf-8")
            )
            batch = payload.get("announcements") or []
            rows.extend(batch)
            total_pages = int(payload.get("totalpages") or 0)
            if page >= total_pages or not batch:
                break

        tz_bj = timezone(timedelta(hours=8))
        out: list[dict[str, Any]] = []
        for r in rows:
            if r.get("secCode") != code or not r.get("adjunctUrl"):
                continue
            title = re.sub(r"<.*?>", "", r.get("announcementTitle", "")).strip()
            pub_ms = r.get("announcementTime")
            pub_iso = (
                datetime.fromtimestamp(pub_ms / 1000.0, tz=tz_bj).isoformat()
                if pub_ms
                else _UNKNOWN_FUTURE_TS
            )
            doc_type, is_noise = classify_filing_title(title)
            out.append(
                {
                    "exchange": "CNINFO",
                    "exchange_ann_id": str(r.get("announcementId") or r["adjunctUrl"]),
                    "title": title,
                    "doc_type": doc_type,
                    "is_noise": is_noise,
                    "published_at": pub_iso,
                    "source_url": f"https://static.cninfo.com.cn/{r['adjunctUrl'].lstrip('/')}",
                }
            )
        return out


class SseFetcher:
    """Shanghai Stock Exchange bulletin catalog fetcher."""

    QUERY_URL = "https://query.sse.com.cn/security/stock/queryCompanyBulletin.do"

    def fetch_catalog(self, code: str, *, start_date: str, end_date: str) -> list[dict[str, Any]]:
        referrer = f"https://www.sse.com.cn/assortment/stock/list/info/announcement/index.shtml?productId={code}"
        rows: list[dict[str, Any]] = []
        page_no = 1
        while page_no <= 10:
            query = urlencode(
                {
                    "isPagination": "true",
                    "pageHelp.pageSize": 100,
                    "pageHelp.pageNo": page_no,
                    "pageHelp.beginPage": page_no,
                    "pageHelp.endPage": page_no,
                    "pageHelp.cacheSize": 1,
                    "productId": code,
                    "securityType": "0101,120100,020100,020200,120200",
                    "beginDate": start_date,
                    "endDate": end_date,
                }
            )
            data = json.loads(
                _http_get(f"{self.QUERY_URL}?{query}", headers={"Referer": referrer}).decode(
                    "utf-8"
                )
            )
            batch = data.get("result") or []
            rows.extend(batch)
            total = int((data.get("pageHelp") or {}).get("total") or 0)
            if len(rows) >= total or not batch:
                break
            page_no += 1

        out: list[dict[str, Any]] = []
        for r in rows:
            rel_url = r.get("URL")
            if not rel_url:
                continue
            title = str(r.get("TITLE", "")).strip()
            sse_date = str(r.get("SSEDATE", ""))[:10]
            doc_type, is_noise = classify_filing_title(title)
            out.append(
                {
                    "exchange": "SSE",
                    "exchange_ann_id": str(r.get("BULLETINID") or rel_url),
                    "title": title,
                    "doc_type": doc_type,
                    "is_noise": is_noise,
                    "published_at": f"{sse_date}T23:59:59+08:00"
                    if sse_date
                    else _UNKNOWN_FUTURE_TS,
                    "source_url": urljoin("https://www.sse.com.cn", rel_url),
                }
            )
        return out


class SzseFetcher:
    """Shenzhen Stock Exchange disclosure catalog fetcher."""

    QUERY_URL = "https://www.szse.cn/api/disc/announcement/annList"

    def fetch_catalog(self, code: str, *, start_date: str, end_date: str) -> list[dict[str, Any]]:
        headers = {
            "Content-Type": "application/json;charset=UTF-8",
            "Referer": "https://www.szse.cn/disclosure/listed/notice/index.html",
        }
        rows: list[dict[str, Any]] = []
        page_num = 1
        while page_num <= 10:
            body = json.dumps(
                {
                    "seDate": [start_date, end_date],
                    "stock": [code],
                    "channelCode": ["listedNotice_disc"],
                    "pageSize": 50,
                    "pageNum": page_num,
                }
            ).encode("utf-8")
            data = json.loads(_http_get(self.QUERY_URL, data=body, headers=headers).decode("utf-8"))
            batch = data.get("data") or []
            rows.extend(batch)
            total = int(data.get("announceCount") or 0)
            if len(rows) >= total or not batch:
                break
            page_num += 1

        out: list[dict[str, Any]] = []
        for r in rows:
            if code not in (r.get("secCode") or []) or not r.get("attachPath"):
                continue
            title = str(r.get("title", "")).strip()
            pub_raw = str(r.get("publishTime", "")).strip()
            if len(pub_raw) == 10:
                pub_iso = f"{pub_raw}T23:59:59+08:00"
            elif " " in pub_raw:
                pub_iso = pub_raw.replace(" ", "T") + "+08:00"
            else:
                pub_iso = _UNKNOWN_FUTURE_TS
            doc_type, is_noise = classify_filing_title(title)
            out.append(
                {
                    "exchange": "SZSE",
                    "exchange_ann_id": str(r.get("id") or r["attachPath"]),
                    "title": title,
                    "doc_type": doc_type,
                    "is_noise": is_noise,
                    "published_at": pub_iso,
                    "source_url": urljoin("https://disc.static.szse.cn", r["attachPath"]),
                }
            )
        return out


class HkexFetcher:
    """HKEXnews title-search catalog fetcher."""

    SEARCH_URL = "https://www1.hkexnews.hk/search/titleSearchServlet.do"
    STOCK_LIST_URL = "https://www1.hkexnews.hk/search/stocklist_active_main.htm"

    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def stock_id_map(self) -> dict[str, str]:
        cache_file = self.cache_dir / "hkex_stock_map.json"
        with _CACHE_LOCK:
            if cache_file.is_file():
                return json.loads(cache_file.read_text(encoding="utf-8"))
            url = "https://www1.hkexnews.hk/ncms/script/eds/activestock_sehk_c.json"
            raw = json.loads(_http_get(url).decode("utf-8"))
            mapping = {
                str(item["c"]).zfill(5): str(item["i"])
                for item in raw
                if "c" in item and "i" in item
            }
            _atomic_write_json(cache_file, mapping)
            return mapping

    def fetch_catalog(self, code: str, *, start_date: str, end_date: str) -> list[dict[str, Any]]:
        stock_id = self.stock_id_map().get(code.zfill(5))
        if not stock_id:
            return []
        params = urlencode(
            {
                "sortDir": 0,
                "sortByOptions": "DateTime",
                "category": 0,
                "market": "SEHK",
                "stockId": stock_id,
                "documentType": -1,
                "fromDate": start_date.replace("-", ""),
                "toDate": end_date.replace("-", ""),
                "title": "",
                "searchType": 0,
                "t1code": -2,
                "t2Gcode": -2,
                "t2code": -2,
                "rowRange": 100,
                "lang": "zh",
            }
        )
        headers = {"Referer": "https://www1.hkexnews.hk/search/titlesearch.xhtml?lang=zh"}
        payload = json.loads(
            _http_get(f"{self.SEARCH_URL}?{params}", headers=headers).decode("utf-8")
        )
        raw_result = payload.get("result")
        rows = json.loads(raw_result) if isinstance(raw_result, str) else (raw_result or [])
        out: list[dict[str, Any]] = []
        for r in rows:
            link = r.get("FILE_LINK")
            if not link:
                continue
            title = str(r.get("TITLE", "")).strip()
            dt_str = str(r.get("DATE_TIME", "")).strip()  # e.g. 29/10/2026 18:30
            pub_iso = _UNKNOWN_FUTURE_TS
            m = re.match(r"(\d{2})/(\d{2})/(\d{4})\s+(\d{2}:\d{2})", dt_str)
            if m:
                pub_iso = f"{m.group(3)}-{m.group(2)}-{m.group(1)}T{m.group(4)}:00+08:00"
            doc_type, is_noise = classify_filing_title(title)
            out.append(
                {
                    "exchange": "HKEX",
                    "exchange_ann_id": str(r.get("NEWS_ID") or link),
                    "title": title,
                    "doc_type": doc_type,
                    "is_noise": is_noise,
                    "published_at": pub_iso,
                    "source_url": urljoin("https://www1.hkexnews.hk", link),
                }
            )
        return out


class LiquidityFetcher:
    """Fetch 20-day average daily turnover in RMB yi from Sohu public endpoint."""

    URL = "https://q.stock.sohu.com/hisHq"

    def fetch_20d_turnover(
        self, codes: Sequence[str], *, end_date: str
    ) -> dict[str, dict[str, Any]]:
        if not codes:
            return {}
        start_dt = (datetime.fromisoformat(end_date) - timedelta(days=50)).strftime("%Y%m%d")
        end_str = end_date.replace("-", "")
        results: dict[str, dict[str, Any]] = {}
        for i in range(0, len(codes), 8):
            chunk = list(codes[i : i + 8])
            params = urlencode(
                {
                    "code": ",".join(["zs_000001", *(f"cn_{c}" for c in chunk)]),
                    "start": start_dt,
                    "end": end_str,
                    "stat": 0,
                    "order": "D",
                    "period": "d",
                    "rt": "json",
                },
                safe=",",
            )
            data = json.loads(
                _http_get(f"{self.URL}?{params}", headers={"User-Agent": "curl/8.7.1"}).decode(
                    "utf-8"
                )
            )
            cal = next((item for item in data if item.get("code") == "zs_000001"), None)
            if not cal or not cal.get("hq"):
                continue
            trading_days = [row[0] for row in cal["hq"][:20]]
            for entry in data:
                code = str(entry.get("code", "")).removeprefix("cn_")
                if code not in chunk:
                    continue
                by_day = {row[0]: row for row in entry.get("hq", [])}
                amounts = [
                    float(by_day[d][8]) / 1e4
                    for d in trading_days
                    if d in by_day and by_day[d][8] not in ("", "-") and float(by_day[d][8]) > 0
                ]
                mean_yi = round(statistics.mean(amounts), 3) if amounts else None
                tier = (
                    "high"
                    if mean_yi is not None and mean_yi >= 3.0
                    else ("medium" if mean_yi is not None and mean_yi >= 0.5 else "low")
                )
                results[f"CN:{code}"] = {
                    "avg_20d_turnover_yi": mean_yi,
                    "sessions": len(amounts),
                    "liquidity_tier": tier,
                    "interval": [trading_days[-1], trading_days[0]] if trading_days else [],
                }
        return results


def sync_symbol_to_vault(
    vault: ResearchVault,
    symbol: str,
    *,
    start_date: str,
    cutoff: str,
    download_periodic: bool = True,
    max_pdfs: int = 4,
) -> dict[str, Any]:
    """Fetch exchange catalog up to cutoff, register metadata, and download periodic PDFs."""
    market_prefix, code = symbol.split(":", 1)
    end_date = cutoff[:10]
    cache_dir = vault.vault_dir / "fetcher_cache"

    if market_prefix == "CN":
        market = "cn-a"
        catalog = CninfoFetcher(cache_dir).fetch_catalog(
            code, start_date=start_date, end_date=end_date
        )
    elif market_prefix == "HK":
        market = "hk"
        catalog = HkexFetcher(cache_dir).fetch_catalog(
            code, start_date=start_date, end_date=end_date
        )
    else:
        raise ValueError(f"unsupported market prefix for sync: {symbol}")

    cutoff_dt = _parse_ts(cutoff, date_only_end_of_day=True)
    registered = 0
    filtered: list[dict[str, Any]] = []
    for item in catalog:
        pub_dt = _parse_ts(item["published_at"], date_only_end_of_day=True)
        if pub_dt > cutoff_dt:
            continue
        vault.register_filing(
            symbol=symbol,
            market=market,
            exchange=item["exchange"],
            exchange_ann_id=item["exchange_ann_id"],
            doc_type=item["doc_type"],
            title=item["title"],
            published_at=item["published_at"],
            source_url=item["source_url"],
            is_noise=bool(item.get("is_noise")),
        )
        registered += 1
        filtered.append(item)

    downloaded = 0
    if download_periodic:
        periodic_types = ("periodic_q3", "periodic_h1", "periodic_fy", "periodic_q1")
        selected: list[dict[str, Any]] = []
        seen_types: set[str] = set()
        for item in sorted(filtered, key=lambda x: x["published_at"], reverse=True):
            if (
                item["doc_type"] in periodic_types
                and not item["is_noise"]
                and item["doc_type"] not in seen_types
            ):
                selected.append(item)
                seen_types.add(item["doc_type"])
            if len(selected) >= max_pdfs:
                break
        for item in selected:
            if vault.has_pdf_for_url(item["source_url"]):
                continue
            if not item["source_url"].lower().endswith(".pdf"):
                continue
            pdf_bytes = _http_get(item["source_url"])
            vault.ingest_pdf_bytes(
                pdf_bytes,
                symbol=symbol,
                market=market,
                exchange=item["exchange"],
                exchange_ann_id=item["exchange_ann_id"],
                doc_type=item["doc_type"],
                title=item["title"],
                published_at=item["published_at"],
                source_url=item["source_url"],
                is_noise=bool(item.get("is_noise")),
            )
            downloaded += 1

    return {
        "symbol": symbol,
        "catalog_registered": registered,
        "pdfs_downloaded": downloaded,
    }
