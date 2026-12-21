"""Fast PDF page extraction, financial-section indexing, and headline metric parsing."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Sequence

# Match HK statement headings, excluding references in review opinions and notes.
_HK_STATEMENT = r"(?m:^[ ]*(?:中期)?(?:簡明)?(?:合併|綜合){}(?:（續）)?[ ]*$)"

_SECTION_RULES: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "headline_metrics",
        "主要会计数据和财务指标",
        re.compile(
            r"主要会计数据|主要财务指标|主要财务数据|財務業績摘要|Financial\s+Highlights", re.I
        ),
    ),
    (
        "mda_guidance",
        "管理层讨论与分析/经营情况",
        re.compile(
            r"管理层讨论与分析|管理層討論與分析|董事会报告|经营情况讨论与分析|Management\s+Discussion",
            re.I,
        ),
    ),
    (
        "income_statement",
        "合并利润表",
        re.compile(
            r"合并利润表|合并损益表|Consolidated\s+Statement\s+of\s+Profit|"
            + _HK_STATEMENT.format("損益表"),
            re.I,
        ),
    ),
    (
        "balance_sheet",
        "合并资产负债表",
        re.compile(
            r"合并资产负债表|合并财务状况表|Consolidated\s+Balance\s+Sheet|"
            + _HK_STATEMENT.format("財務狀況表"),
            re.I,
        ),
    ),
    (
        "cashflow_statement",
        "合并现金流量表",
        re.compile(
            r"合并现金流量表|Consolidated\s+Statement\s+of\s+Cash\s+Flows|"
            + _HK_STATEMENT.format("現金流量表"),
            re.I,
        ),
    ),
    (
        "parent_statements",
        "母公司财务报表",
        re.compile(r"母公司资产负债表|母公司利润表|母公司现金流量表|公司资产负债表"),
    ),
    (
        "segment_info",
        "分部信息与主营业务分行业/产品",
        re.compile(
            r"分部信息|分部报告|主营业务分行业|主营业务分产品|营业收入及营业成本|Segment\s+Information",
            re.I,
        ),
    ),
    (
        "share_capital_buyback",
        "股本变动、库存股与回购注销",
        re.compile(
            r"股份变动|股本变动|库存股|回购股份|股权激励|限制性股票|Share\s+Capital|Repurchase",
            re.I,
        ),
    ),
    (
        "capex_cip",
        "在建工程、固定资产与资本开支",
        re.compile(r"在建工程|重要在建工程|固定资产|重大资本开支|购建固定资产"),
    ),
    (
        "debt_restricted_cash",
        "受限资金、借款及偿债能力",
        re.compile(r"所有权或使用权受到限制|受限货币资金|货币资金|短期借款|长期借款|应付债券"),
    ),
    (
        "convertible_bonds",
        "可转换公司债券/转股条款",
        re.compile(r"可转换公司债券|可转债|转股价格|回售|赎回条款|Convertible\s+Bonds", re.I),
    ),
    (
        "related_party",
        "关联方及关联交易",
        re.compile(
            r"关联方及关联交易|重大关联交易|关联交易|關聯方交易|Related\s+Party", re.I
        ),
    ),
    (
        "dividend_tax",
        "利润分配、分红派息及税务",
        re.compile(r"利润分配|分红派息|现金分红|红利税|代扣代缴|Dividend", re.I),
    ),
    (
        "top_customers_suppliers",
        "前五大客户与供应商",
        re.compile(r"前五名客户|前五大客户|前五名供应商|前五大供应商|主要销售客户"),
    ),
    (
        "capacity_utilization",
        "产能、产量与销量利用情况",
        re.compile(r"产能利用率|设计产能|在建产能|产销量情况|销售量|生产量"),
    ),
)

_UNIT_RE = re.compile(r"单位[:：]\s*(人民币\s*)?(亿元|百万元|万元|千元|元|港元|百万港元|千港元)")
_NUM_LINE_RE = re.compile(
    r"([（(]\s*-?\d{1,3}(?:,\d{3})+(?:\.\d+)?\s*[）)]|"
    r"[（(]\s*-?\d+(?:\.\d+)?\s*[）)]|"
    r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|"
    r"-?\d+(?:\.\d+)?)"
)


def _parse_numeric_token(token: str) -> tuple[float, bool] | None:
    raw = token.strip()
    negative = False
    if (raw.startswith("(") and raw.endswith(")")) or (raw.startswith("（") and raw.endswith("）")):
        negative = True
        raw = raw[1:-1].strip()
    clean = raw.replace(",", "")
    if re.fullmatch(r"20[123]\d", clean) and not negative:
        return None
    val = float(clean)
    if negative and val > 0:
        val = -val
    return val, True


def extract_pdf_pages(pdf_path: Path) -> tuple[list[str], str]:
    """Extract per-page text preferring PyMuPDF, falling back cleanly to pypdf."""
    path = Path(pdf_path)
    try:
        import pymupdf

        with pymupdf.open(path) as doc:
            pages = [page.get_text("text", sort=True) or "" for page in doc]
        return pages, "pymupdf"
    except ImportError:
        pass

    from pypdf import PdfReader

    reader = PdfReader(str(path))
    pages = [(page.extract_text() or "") for page in reader.pages]
    return pages, "pypdf"


def detect_sections(pages: Sequence[str]) -> list[dict[str, Any]]:
    """Detect financial report sections and compact page ranges (1-indexed)."""
    if not pages:
        return []
    hits: dict[str, list[int]] = {}
    for page_no, raw_text in enumerate(pages, start=1):
        compact = re.sub(r"[ \t\u3000]+", " ", raw_text)
        # Skip dense table-of-contents lines when a single page matches too many sections at once.
        matched_keys: list[str] = []
        for key, _title, pattern in _SECTION_RULES:
            if pattern.search(compact):
                matched_keys.append(key)
        is_toc_like = page_no <= 8 and (
            len(matched_keys) >= 6 or re.match(r"\s*目\s*[錄录]", compact)
        )
        if is_toc_like:
            continue
        for key in matched_keys:
            hits.setdefault(key, []).append(page_no)

    title_by_key = {key: title for key, title, _ in _SECTION_RULES}
    sections: list[dict[str, Any]] = []
    for key, _title, _ in _SECTION_RULES:
        page_list = hits.get(key)
        if not page_list:
            continue
        # Group contiguous or near-contiguous pages (gap <= 2) into spans
        span_start = page_list[0]
        span_end = page_list[0]
        spans: list[tuple[int, int]] = []
        for p in page_list[1:]:
            if p <= span_end + 2:
                span_end = p
            else:
                spans.append((span_start, span_end))
                span_start = span_end = p
        spans.append((span_start, span_end))
        # Keep up to 3 most relevant spans per section to avoid noise
        for s_start, s_end in spans[:3]:
            sections.append(
                {
                    "section_key": key,
                    "title": title_by_key[key],
                    "start_page": s_start,
                    "end_page": s_end,
                }
            )
    return sections


def extract_headline_metrics(pages: Sequence[str]) -> dict[str, Any]:
    """Deterministically parse headline accounting figures and units from front pages."""
    front = pages[:15]
    unit = None
    metrics: dict[str, dict[str, Any]] = {}
    targets = (
        ("revenue", re.compile(r"营业(?:总)?收入")),
        ("net_profit_parent", re.compile(r"归属于上市公司股东的净利润")),
        ("net_profit_deducted", re.compile(r"归属于上市公司股东的扣除非经常性损益的净利润")),
        ("operating_cashflow", re.compile(r"经营活动产生的现金流量净额")),
        ("total_assets", re.compile(r"总资产")),
        ("equity_parent", re.compile(r"归属于上市公司股东的所有者权益|归属于上市公司股东的净资产")),
    )
    for page_no, text in enumerate(front, start=1):
        if unit is None:
            unit_match = _UNIT_RE.search(text)
            if unit_match:
                unit = unit_match.group(2)
        for line in text.splitlines():
            clean = re.sub(r"\s+", " ", line).strip()
            if not clean:
                continue
            for metric_key, pat in targets:
                if metric_key in metrics:
                    continue
                if pat.search(clean):
                    nums = _NUM_LINE_RE.findall(clean)
                    parsed: list[float] = []
                    for token in nums:
                        item = _parse_numeric_token(token)
                        if item is not None:
                            parsed.append(item[0])
                    if parsed:
                        metrics[metric_key] = {
                            "value": parsed[0],
                            "all_columns": parsed[:4],
                            "page": page_no,
                            "raw_line": clean[:160],
                        }
    return {"unit": unit, "metrics": metrics}
