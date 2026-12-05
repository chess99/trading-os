from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit

from .research_assets.research_flow import _report_period

POOL_PATH = Path("screening/cn-a/value-quality/pool.json")
CURRENT_PATH = POOL_PATH.with_name("current.md")
DEFAULT_METHODOLOGY_PATH = "prompts/screening/cn-a-value-quality.md"
TIERS = ("core_moat", "quality_research")
TIER_TITLES = {"core_moat": "A：核心护城河池", "quality_research": "B：质量研究池"}
TRACKS = ("compounder", "inflection_growth")
TRACK_TITLES = {"compounder": "复利质量", "inflection_growth": "产业拐点与成长"}
_TOPIC_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
GROUPS = (
    "consumer_brand_network",
    "healthcare_platform",
    "technology_industrial",
    "infrastructure_finance_resource",
)
GROUP_TITLES = dict(
    zip(
        GROUPS,
        (
            "消费、品牌与网络",
            "医疗平台、产品与牌照",
            "科技与工业制造",
            "基础设施、金融与资源",
        ),
        strict=True,
    )
)
_CARD_FIELDS = {"moat", "owner_cash", "risks", "tier_reason"}
MARKETS = ("cn-a", "hk", "us")
MARKET_PREFIXES = {"cn-a": "CN:", "hk": "HK:", "us": "US:"}
_SYMBOL_RE = re.compile(r"(?:CN:[0-9]{6}|HK:[0-9]{5}|US:[A-Z]{1,5}(?:[.-][A-Z])?)")
# Explicit contamination only; product prices and loan yields are operating facts.
_FORBIDDEN = re.compile(
    r"股价|现价|市值|估值|折价|目标价|买入价|关注价|安全边际|仓位|买入|卖出|加仓|减仓|"
    r"建仓|止损|止盈|价格触发|投资授权|收益率门槛|证券溢价|"
    r"(?<![a-zA-Z])(?:IRR|PE|PB|buy_now|armed|rearm|covered|stale|candidate)(?![a-zA-Z])|"
    r"report_path|return_model|research_status|task_id|research[/\\]companies",
    re.IGNORECASE,
)
_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


class QualityPoolError(ValueError):
    """Invalid independent quality pool."""


def _text(value: object, label: str, *, screened: bool = True) -> str:
    if not isinstance(value, str) or not value.strip():
        raise QualityPoolError(f"{label} 必须是非空字符串")
    result = value.strip()
    if screened and _FORBIDDEN.search(result):
        raise QualityPoolError(f"{label} 含行情、交易或单公司研究耦合内容")
    return result


def _object(value: object, fields: set[str], label: str) -> dict:
    if not isinstance(value, dict) or set(value) != fields:
        raise QualityPoolError(f"{label} 字段必须为：{', '.join(sorted(fields))}")
    return value


def _date(value: object, label: str) -> str:
    value = _text(value, label)
    try:
        if date.fromisoformat(value).isoformat() == value:
            return value
    except ValueError:
        pass
    raise QualityPoolError(f"{label} 必须是 YYYY-MM-DD 日期")


def _symbol(value: object) -> str:
    if not isinstance(value, str) or not _SYMBOL_RE.fullmatch(value):
        raise QualityPoolError("证券代码必须形如 CN:600000、HK:00700 或 US:MSFT")
    return value


def _array(value: object, label: str) -> list:
    if not isinstance(value, list):
        raise QualityPoolError(f"{label} 必须是数组")
    return value


def _sources(value: object) -> tuple[dict[str, str], ...]:
    values = _array(value, "sources")
    if not 1 <= len(values) <= 3:
        raise QualityPoolError("sources 必须有 1—3 个公开来源")
    result = []
    for raw in values:
        raw = _object(raw, {"title", "url"}, "source")
        title = _text(raw["title"], "source.title")
        url = _text(raw["url"], "source.url", screened=False)
        try:
            parsed = urlsplit(url)
            valid = parsed.scheme in ("https", "http") and parsed.hostname
        except ValueError:
            valid = False
        if not valid or any(c.isspace() for c in url):
            raise QualityPoolError("来源必须使用有效公开 HTTP(S) URL")
        result.append({"title": title, "url": url})
    if len({r["url"] for r in result}) != len(result):
        raise QualityPoolError("来源 URL 不得重复")
    return tuple(result)


def _metrics(value: object, sources: list, as_of: str) -> dict[str, Any]:
    m = _object(value, {"as_of", "basis", "items", "history", "history_metric",
                        "history_source", "note"}, "metrics")
    observed = _date(m["as_of"], "metrics.as_of")
    if observed > as_of:
        raise QualityPoolError("指标核对日期不能晚于筛选日期")
    items = []
    for item in _array(m["items"], "metrics.items"):
        item = _object(item, {"label", "value", "period", "source"}, "metric")
        if type(item["source"]) is not int or not 0 <= item["source"] < len(sources):
            raise QualityPoolError("指标来源序号无效")
        items.append({**{k: _text(item[k], f"metric.{k}")
                         for k in ("label", "value", "period")}, "source": item["source"]})
    if not 1 <= len(items) <= 6 or len({i["label"] for i in items}) != len(items):
        raise QualityPoolError("每家公司须有1—6个不重复经营指标")
    history = []
    for item in _array(m["history"], "metrics.history"):
        item = _object(item, {"period", "value"}, "history item")
        history.append({k: _text(item[k], f"history.{k}") for k in item})
    if len({h["period"] for h in history}) != len(history) or len(history) > 10:
        raise QualityPoolError("历史期间必须唯一且不超过10个")
    if history:
        if (type(m["history_source"]) is not int
                or not 0 <= m["history_source"] < len(sources)):
            raise QualityPoolError("历史指标来源序号无效")
        metric = _text(m["history_metric"], "history_metric")
    else:
        if m["history_source"] is not None or m["history_metric"] is not None:
            raise QualityPoolError("空历史不应指定指标或来源")
        metric = None
    return {"as_of": observed, "basis": _text(m["basis"], "basis"), "items": items,
            "history": history, "history_metric": metric,
            "history_source": m["history_source"], "note": _text(m["note"], "note")}


@dataclass(frozen=True)
class QualityPoolCompany:
    symbol: str
    name: str
    industry: str
    tier: str
    group: str
    moat: str
    owner_cash: str
    risks: str
    tier_reason: str
    sources: tuple[dict[str, str], ...]
    issuer: str | None = None
    research_question: str | None = None
    metrics: dict[str, Any] | None = None
    track: str | None = None
    industry_topic: str | None = None


@dataclass(frozen=True)
class QualityPool:
    schema_version: int
    as_of: str
    methodology: str
    philosophy: str
    universe: dict[str, Any]
    review: dict[str, Any]
    companies: tuple[QualityPoolCompany, ...]

    def payload(self) -> dict[str, Any]:
        result = json.loads(json.dumps(asdict(self), ensure_ascii=False))
        for company in result["companies"]:
            if company.get("track") is None:
                company.pop("track", None)
            if company.get("industry_topic") is None:
                company.pop("industry_topic", None)
            if self.schema_version == 2:
                for key in ("issuer", "metrics"):
                    company.pop(key, None)
                if company["research_question"] is None:
                    company.pop("research_question")
        return result

    def status(self) -> dict[str, Any]:
        tiers = Counter(c.tier for c in self.companies)
        groups = Counter(c.group for c in self.companies)
        tracks = Counter((c.track or "compounder") for c in self.companies)
        return {
            "as_of": self.as_of,
            "universe_as_of": self.universe["as_of"],
            "universe_count": len(self.universe["securities"]),
            "pool_count": len(self.companies),
            "tier_counts": {t: tiers[t] for t in TIERS},
            "track_counts": {t: tracks[t] for t in TRACKS},
            "group_counts": {g: groups[g] for g in GROUPS},
            "reviewed_count": len(self.review["reviewed_symbols"]),
            "missing_baseline_count": len(self.review["missing_baseline_symbols"]),
        }


def parse_quality_pool(payload: object) -> QualityPool:
    p = _object(
        payload,
        {
            "schema_version",
            "as_of",
            "methodology",
            "philosophy",
            "universe",
            "review",
            "companies",
        },
        "价值质量池 v2",
    )
    if type(p["schema_version"]) is not int or p["schema_version"] not in (2, 3):
        raise QualityPoolError("仅支持 schema_version=2 或 3")
    extended = p["schema_version"] == 3
    as_of = _date(p["as_of"], "as_of")
    u = _object(p["universe"], {"as_of", "sources", "securities"}, "universe")
    universe_date = _date(u["as_of"], "universe.as_of")
    if universe_date > as_of:
        raise QualityPoolError("证券清单日期不能晚于筛选日期")
    if not isinstance(u["securities"], dict) or not u["securities"]:
        raise QualityPoolError("universe.securities 必须是非空代码与标准简称映射")
    identities = {_symbol(k): _text(v, "证券简称") for k, v in u["securities"].items()}
    universe = {
        "as_of": universe_date,
        "sources": list(_sources(u["sources"])),
        "securities": dict(sorted(identities.items())),
    }
    r = _object(
        p["review"],
        {
            "baseline_as_of",
            "baseline_count",
            "missing_baseline_symbols",
            "reviewed_symbols",
            "scope_note",
            "omission_check",
            "admission_check",
        } | ({"exclusions"} if extended else set()),
        "review",
    )
    baseline_date = _date(r["baseline_as_of"], "review.baseline_as_of")
    if baseline_date > as_of or type(r["baseline_count"]) is not int or r["baseline_count"] < 0:
        raise QualityPoolError("历史财务基线日期或数量不合法")
    review = {"baseline_as_of": baseline_date, "baseline_count": r["baseline_count"]}
    for field in ("missing_baseline_symbols", "reviewed_symbols"):
        symbols = [_symbol(s) for s in _array(r[field], field)]
        if len(set(symbols)) != len(symbols) or not set(symbols) <= identities.keys():
            raise QualityPoolError(f"{field} 必须为证券清单内的不重复代码")
        review[field] = sorted(symbols)
    for field in ("scope_note", "omission_check", "admission_check"):
        review[field] = _text(r[field], field)
    if extended:
        exclusions = []
        for exclusion in _array(r["exclusions"], "exclusions"):
            exclusion = _object(exclusion, {"symbol", "reason"}, "exclusion")
            symbol = _symbol(exclusion["symbol"])
            if symbol not in review["reviewed_symbols"]:
                raise QualityPoolError("排除对象必须属于实际复核范围")
            exclusions.append({"symbol": symbol, "reason": _text(exclusion["reason"], "reason")})
        if len({e["symbol"] for e in exclusions}) != len(exclusions):
            raise QualityPoolError("排除对象重复")
        review["exclusions"] = sorted(exclusions, key=lambda e: e["symbol"])
    companies = []
    seen = set()
    required_company_fields = {
        "symbol",
        "name",
        "industry",
        "tier",
        "group",
        "sources",
        *_CARD_FIELDS,
    } | ({"issuer", "research_question", "metrics"} if extended else set())
    optional_company_fields = {"track", "industry_topic", "research_question"}
    for raw in _array(p["companies"], "companies"):
        if not isinstance(raw, dict):
            raise QualityPoolError("company 必须是 JSON 对象")
        raw_keys = set(raw)
        if not required_company_fields <= raw_keys or not raw_keys <= (
            required_company_fields | optional_company_fields
        ):
            raise QualityPoolError(
                "company（不得耦合单公司研究、行情或交易字段）字段必须为："
                + ", ".join(sorted(required_company_fields))
            )
        c = raw
        symbol = _symbol(c["symbol"])
        if symbol in seen:
            raise QualityPoolError(f"重复证券：{symbol}")
        seen.add(symbol)
        if symbol not in identities or c["name"] != identities[symbol]:
            raise QualityPoolError(f"{symbol} 代码或名称与独立证券清单不符")
        if c["tier"] not in TIERS or c["group"] not in GROUPS:
            raise QualityPoolError(f"{symbol} 分层或分组不合法")
        raw_track = c.get("track")
        track: str | None = None
        if raw_track is not None:
            if not isinstance(raw_track, str) or raw_track not in TRACKS:
                raise QualityPoolError(f"{symbol} 筛选轨道必须为：{' / '.join(TRACKS)}")
            track = raw_track
        raw_topic = c.get("industry_topic")
        industry_topic: str | None = None
        if raw_topic is not None:
            topic_text = _text(raw_topic, f"{symbol}.industry_topic")
            if not _TOPIC_RE.fullmatch(topic_text):
                raise QualityPoolError(f"{symbol} industry_topic 格式不合法")
            industry_topic = topic_text
        companies.append(
            QualityPoolCompany(
                symbol=symbol,
                name=identities[symbol],
                industry=_text(c["industry"], "industry"),
                tier=c["tier"],
                group=c["group"],
                sources=_sources(c["sources"]),
                issuer=_symbol(c["issuer"]) if extended else None,
                research_question=_text(c["research_question"], "research_question")
                if "research_question" in c else None,
                metrics=_metrics(c["metrics"], c["sources"], as_of) if extended else None,
                track=track,
                industry_topic=industry_topic,
                **{f: _text(c[f], f"{symbol}.{f}") for f in _CARD_FIELDS},
            )
        )
    if not seen <= set(review["reviewed_symbols"]):
        raise QualityPoolError("入池公司必须包含在本轮 reviewed_symbols 中")
    if extended:
        excluded = {e["symbol"] for e in review["exclusions"]}
        if seen & excluded or seen | excluded != set(review["reviewed_symbols"]):
            raise QualityPoolError("实际复核范围必须由入选及排除对象完整且互斥地组成")
    companies.sort(key=lambda c: (TIERS.index(c.tier), GROUPS.index(c.group), c.symbol))
    return QualityPool(
        p["schema_version"],
        as_of,
        _text(p["methodology"], "methodology", screened=False),
        _text(p["philosophy"], "philosophy"),
        universe,
        review,
        tuple(companies),
    )


def _markdown(value: str) -> str:
    return value.replace("|", "／").replace("\r", " ").replace("\n", " ")


def render_current_pool(pool: QualityPool) -> str:
    s = pool.status()
    markets = {symbol[:2] for symbol in pool.universe["securities"]}
    title = {"CN": "全 A 股价值质量池", "HK": "港股精选价值质量池",
             "US": "美股精选价值质量池"}.get(next(iter(markets)), "跨市场价值质量池")
    lines = [
        "# " + (title if len(markets) == 1 else "跨市场价值质量池"),
        "",
        f"筛选复核日期：{pool.as_of}。方法：{pool.methodology}。",
        "",
        pool.philosophy,
        "",
        f"当前 **{s['pool_count']} 家**：核心 **{s['tier_counts']['core_moat']} 家**，"
        f"验证层 **{s['tier_counts']['quality_research']} 家**。",
        "",
        "本池只表达商业质量与持续研究价值，不表达买入、仓位、当前估值或单公司研究状态。",
        "",
        f"证券清单：{pool.universe['as_of']}，{s['universe_count']} 家。"
        f"本轮重点复核 {s['reviewed_count']} 家；"
        f"缺少旧财务基线 {s['missing_baseline_count']} 家。",
        "",
        pool.review["scope_note"],
        "",
        "遗漏检查：" + pool.review["omission_check"],
        "",
        "误入检查：" + pool.review["admission_check"],
        "",
    ]
    for tier in TIERS:
        lines.extend([f"## {TIER_TITLES[tier]}（{s['tier_counts'][tier]} 家）", ""])
        for group in GROUPS:
            subset = [c for c in pool.companies if c.tier == tier and c.group == group]
            if not subset:
                continue
            lines.extend([f"### {GROUP_TITLES[group]}（{len(subset)} 家）", ""])
            for c in subset:
                lines.extend(
                    [
                        f"#### {c.symbol[3:]} {_markdown(c.name)} · {_markdown(c.industry)}",
                        "",
                        "- 竞争优势：" + _markdown(c.moat),
                        "- 普通股现金：" + _markdown(c.owner_cash),
                        "- 主要反证：" + _markdown(c.risks),
                        "- 分层理由：" + _markdown(c.tier_reason),
                        *(["- 筛选轨道：" + TRACK_TITLES[c.track]]
                          if c.track == "inflection_growth" else []),
                        *(["- 关联行业主题：" + c.industry_topic]
                          if c.industry_topic else []),
                        *(["- 关键研究问题：" + _markdown(c.research_question)]
                          if c.research_question else []),
                        *(["- 指标（" + c.metrics["basis"] + "）：" + "；".join(
                            f"{item['label']} {item['value']}（{item['period']}）"
                            for item in c.metrics["items"]), "- 指标口径：" + c.metrics["note"]]
                          if c.metrics else []),
                        "- 来源："
                        + "；".join(
                            f"[{_markdown(src['title'])}](<{src['url']}>)" for src in c.sources
                        ),
                        "",
                    ]
                )
    if pool.review.get("exclusions"):
        lines.extend(["## 范围内未纳入公司", ""])
        for item in pool.review["exclusions"]:
            lines.append(f"- {item['symbol']} {pool.universe['securities'][item['symbol']]}："
                         + _markdown(item["reason"]))
    return "\n".join(lines).rstrip() + "\n"


@contextmanager
def _exclusive_lock(path: Path) -> Iterator[None]:
    with _LOCKS_GUARD:
        local = _LOCKS.setdefault(str(path.resolve()), threading.RLock())
    path.parent.mkdir(parents=True, exist_ok=True)
    with local, path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


@dataclass(frozen=True)
class SelectionMember:
    symbol: str
    name: str
    tier: str


@dataclass(frozen=True)
class PeriodSelection:
    market: str
    period: str
    pool_as_of: str
    companies: tuple[SelectionMember, ...]


@dataclass(frozen=True)
class PoolWriteResult:
    pool: QualityPool
    projection_current: bool
    warning: str | None = None


class QualityPoolStore:
    def __init__(self, root: Path, market: str = "cn-a"):
        if market not in MARKETS:
            raise QualityPoolError("不支持的筛选市场")
        self.market = market
        self.root = root.resolve()
        self.pool_path = self.root / "screening" / market / "value-quality/pool.json"
        self.current_path = self.pool_path.with_name("current.md")
        self.lock_path = self.pool_path.with_suffix(".json.lock")

    def _validate_methodology(self, pool: QualityPool) -> None:
        if any(
            not symbol.startswith(MARKET_PREFIXES[self.market])
            for symbol in pool.universe["securities"]
        ):
            raise QualityPoolError("证券清单与目标市场不一致")
        bridge = self.root / "research/markets/ah-southbound-bridge.json"
        if self.market == "hk" and bridge.exists():
            rules = json.loads(bridge.read_text(encoding="utf-8"))
            excluded = set(rules.get("researchOnly", {}).get("symbols", []))
            snapshot = rules.get("eligibility")
            eligible = set(snapshot["stocks"]) if snapshot is not None else None
            conflicts = sorted(company.symbol for company in pool.companies
                               if company.symbol in excluded or (eligible is not None and company.symbol not in eligible))
            if conflicts:
                raise QualityPoolError(f"港股通不可买标的仅供独立研究：{', '.join(conflicts)}")
            if snapshot and snapshot.get("asOf") == pool.as_of:
                missing = sorted(eligible - pool.universe["securities"].keys())
                if missing:
                    raise QualityPoolError(f"本轮证券母表遗漏当日港股通股票：{', '.join(missing)}")
        path = (self.root / pool.methodology).resolve()
        if not path.is_relative_to(self.root) or not path.is_file():
            raise QualityPoolError("methodology 必须指向仓库内存在的文件")

    def read(self) -> QualityPool:
        try:
            payload = json.loads(self.pool_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise QualityPoolError(f"无法读取有效价值质量池：{exc}") from exc
        pool = parse_quality_pool(payload)
        self._validate_methodology(pool)
        return pool

    def _selection_path(self, period: str) -> Path:
        slot, separator, reviewed_on = period.partition("@")
        label = _report_period(slot)
        if separator:
            label += "@" + _date(reviewed_on, "轮次日期")
        return self.pool_path.parent / "periods" / f"{label}.json"

    def read_selection(self, period: str) -> PeriodSelection:
        path = self._selection_path(period)
        data = _object(json.loads(path.read_text(encoding="utf-8")),
                       {"market", "period", "pool_as_of", "companies"}, "周期名单")
        if data["market"] != self.market or data["period"] != period:
            raise QualityPoolError(f"周期名单与市场或周期不符：{path}")
        members = []
        seen = set()
        for entry in _array(data["companies"], "companies"):
            row = _object(entry, {"symbol", "name", "tier"}, "入选证券")
            symbol = _symbol(row["symbol"])
            if symbol in seen or not symbol.startswith(MARKET_PREFIXES[self.market]):
                raise QualityPoolError(f"周期名单证券重复或市场不符：{symbol}")
            if row["tier"] not in TIERS:
                raise QualityPoolError(f"周期名单分层不合法：{symbol}")
            members.append(SelectionMember(symbol, _text(row["name"], "name"), row["tier"]))
            seen.add(symbol)
        return PeriodSelection(
            self.market, period, _date(data["pool_as_of"], "pool_as_of"), tuple(members)
        )

    def preview_selection(self, period: str) -> PeriodSelection:
        if self._selection_path(period).exists():
            return self.read_selection(period)
        pool = self.read()
        return PeriodSelection(
            self.market, period, pool.as_of,
            tuple(SelectionMember(c.symbol, c.name, c.tier) for c in pool.companies),
        )

    def freeze_selection(
        self, period: str, *, expected: PeriodSelection | None = None
    ) -> PeriodSelection:
        path = self._selection_path(period)
        with _exclusive_lock(self.lock_path):
            selection = self.preview_selection(period)
            if expected is not None and selection != expected:
                raise QualityPoolError("本轮名单已变化，请重新预览排期")
            if not path.exists():
                content = json.dumps(asdict(selection), ensure_ascii=False, indent=2)
                _atomic_write_text(path, content + "\n")
            return selection

    def projection_current(self, pool: QualityPool) -> bool:
        try:
            return self.current_path.read_text(encoding="utf-8") == render_current_pool(pool)
        except (OSError, UnicodeError):
            return False

    def replace(self, payload: object) -> PoolWriteResult:
        pool = parse_quality_pool(payload)
        self._validate_methodology(pool)
        normalized = json.dumps(pool.payload(), ensure_ascii=False, indent=2) + "\n"
        current = render_current_pool(pool)
        with _exclusive_lock(self.lock_path):
            # JSON is the sole commit point; a failed projection cannot uncommit it.
            _atomic_write_text(self.pool_path, normalized)
            try:
                _atomic_write_text(self.current_path, current)
            except OSError as exc:
                return PoolWriteResult(
                    pool, False, f"名单已保存；投影更新失败，请运行 rebuild：{exc}"
                )
        return PoolWriteResult(pool, True)

    def rebuild(self) -> QualityPool:
        with _exclusive_lock(self.lock_path):
            pool = self.read()
            _atomic_write_text(self.current_path, render_current_pool(pool))
        return pool

    def validate(self) -> QualityPool:
        pool = self.read()
        if not self.projection_current(pool):
            raise QualityPoolError(
                "current.md 不是 pool.json 的确定性投影；请运行 quality-pool rebuild"
            )
        for path in (self.pool_path.parent / "periods").glob("*.json"):
            self.read_selection(path.stem)
        return pool
