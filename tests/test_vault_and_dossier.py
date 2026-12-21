"""Tests for point-in-time Vault, Chinese recall, anti-anchoring dossier, and Stage-0 triage."""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf

from trading_os.data import (
    ResearchVault,
    build_facts_dossier,
    build_prior_review_pack,
    build_sector_pack,
    classify_filing_title,
    detect_sections,
    screen_triage,
)

ROOT = Path(__file__).resolve().parents[1]


def _make_pdf(path: Path, pages_html: list[str]) -> Path:
    doc = pymupdf.open()
    for html in pages_html:
        page = doc.new_page()
        page.insert_htmlbox(pymupdf.Rect(40, 40, 540, 760), html)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)
    doc.close()
    return path


def test_vault_point_in_time_cutoff_and_chinese_recall(tmp_path):
    vault = ResearchVault(tmp_path / "vault")
    pdf1 = _make_pdf(
        tmp_path / "h1.pdf",
        [
            "<p>2026年半年度报告 主要会计数据 单位：万元 营业收入 12,345.67 归属于上市公司股东的净利润 2,345.67</p>",
            "<p>合并资产负债表 货币资金 5000 万元，其中受限货币资金 300 万元。</p>",
            "<p>分部信息：智能汽车照明收入 25.73 亿元，产能利用率 71.3%。</p>",
        ],
    )
    pdf2 = _make_pdf(
        tmp_path / "future.pdf",
        [
            "<p>2026年12月未来公告：大客户重大违约事件。</p>",
        ],
    )

    res1 = vault.ingest_pdf(
        pdf1,
        symbol="CN:601799",
        market="cn-a",
        exchange="SSE",
        exchange_ann_id="ann-h1",
        doc_type="periodic_h1",
        title="星宇股份2026年半年度报告",
        published_at="2026-08-27T18:00:00+08:00",
        source_url="https://static.cninfo.com.cn/finalpage/2026-08-27/h1.pdf",
    )
    assert res1["page_count"] == 3
    assert res1["deduplicated"] is False

    # Same PDF bytes under another URL should deduplicate parsing
    res1_dup = vault.ingest_pdf(
        pdf1,
        symbol="CN:601799",
        market="cn-a",
        exchange="CNINFO",
        exchange_ann_id="ann-h1-mirror",
        doc_type="periodic_h1",
        title="星宇股份2026年半年度报告（镜像）",
        published_at="2026-08-27T18:00:00+08:00",
        source_url="https://www.sse.com.cn/mirror/h1.pdf",
    )
    assert res1_dup["deduplicated"] is True

    # Future filing published after cutoff must NEVER leak into queries at cutoff
    vault.ingest_pdf(
        pdf2,
        symbol="CN:601799",
        market="cn-a",
        exchange="SSE",
        exchange_ann_id="ann-future",
        doc_type="other",
        title="期后违约公告",
        published_at="2026-12-05T18:00:00+08:00",
        source_url="https://www.sse.com.cn/future.pdf",
    )

    q_before = vault.query_pages(
        "CN:601799",
        cutoff="2026-11-27T16:00:00+08:00",
        keywords=["分部", "产能"],
        max_chars=4000,
    )
    assert q_before["match_count"] >= 1
    assert any("智能汽车照明" in m["text"] for m in q_before["matches"])
    assert all("未来公告" not in m["text"] for m in q_before["matches"])

    # Section-filtered query
    q_sec = vault.query_pages(
        "CN:601799",
        cutoff="2026-11-27T16:00:00+08:00",
        section="segment_info",
        max_chars=4000,
    )
    assert any(m["page_no"] == 3 for m in q_sec["matches"])


def test_two_stage_anti_anchoring_dossier_and_sector_pack(tmp_path):
    # Setup minimal repo structure with prior valuation and H1 opening bridge
    (tmp_path / "screening/cn-a/value-quality").mkdir(parents=True)
    (tmp_path / "screening/cn-a/value-quality/pool.json").write_text(
        json.dumps(
            {
                "companies": [
                    {
                        "symbol": "CN:002475",
                        "name": "立讯精密",
                        "tier": "core_moat",
                        "track": "compounder",
                        "industry_topic": "electronics-manufacturing",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "research/markets").mkdir(parents=True)
    (tmp_path / "research/markets/ah-southbound-bridge.json").write_text(
        json.dumps(
            {
                "ahPairs": [
                    {
                        "aSymbol": "CN:002475",
                        "hSymbol": "HK:09999",
                        "southboundDividendTaxRate": 0.2,
                        "taxNote": "H股个人20%",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "research/benchmarks").mkdir(parents=True)
    (tmp_path / "research/benchmarks/global-leaders.json").write_text(
        json.dumps(
            {
                "leaders": [
                    {
                        "symbol": "US:AAPL",
                        "name": "Apple",
                        "industryTopic": "electronics-manufacturing",
                        "benchmarkRole": "核心下游链主",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "research").mkdir(exist_ok=True)
    (tmp_path / "research/publications.json").write_text(
        json.dumps(
            {
                "documents": [
                    {
                        "kind": "industry",
                        "topic": "electronics-manufacturing",
                        "status": "published",
                        "version": "2026-11-01",
                        "title": "电子制造",
                        "industryState": {
                            "cycleStage": "upcycle_tight",
                            "profitPoolTrend": "expanding",
                            "macroAlignment": "tailwind",
                            "inflectionCandidate": True,
                            "keyDrivers": ["AI算力资本开支"],
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    # Prior report & H1 input
    h1_models = tmp_path / "research/companies/CN/002475/models"
    h1_models.mkdir(parents=True)
    (h1_models / "2026-H1-input.json").write_text(
        json.dumps(
            {
                "opening": {"diluted_shares": 7_200_000_000, "unrestricted_cash": 300.0},
                "paths": {"base_low": {"discount_rate": 0.10}},
            }
        ),
        encoding="utf-8",
    )
    h1_rep = tmp_path / "research/companies/CN/002475/reports/2026-H1.md"
    h1_rep.parent.mkdir(parents=True)
    h1_rep.write_text(
        "# 旧报告\n\n| 前次假设 | 本期实际 | 判断变化 | 估值影响 |\n|---|---|---|---|\n| 良率95% | 待核 | 待核 | 待核 |\n",
        encoding="utf-8",
    )

    state_file = tmp_path / "coverage/cn-a/research_state.jsonl"
    state_file.parent.mkdir(parents=True)
    state_file.write_text(
        json.dumps(
            {
                "symbol": "CN:002475",
                "name": "立讯精密",
                "status": "covered",
                "report_period": "2026-H1",
                "information_cutoff": "2026-09-01T16:00:00+08:00",
                "basis_report_path": "research/companies/CN/002475/reports/2026-H1.md",
                "value_range": {"low": 41.23, "high": 49.87, "currency": "CNY"},
                "summary": "旧估值结论剧透文本",
                "decision_profile": {
                    "industry_topic": "electronics-manufacturing",
                    "thesis_breakers": ["毛利率跌破9%"],
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )

    vault = ResearchVault(tmp_path / "vault")
    out_dir = tmp_path / "work"
    facts_res = build_facts_dossier(
        tmp_path,
        vault,
        "CN:002475",
        "2026-Q3",
        cutoff="2026-12-06T16:00:00+08:00",
        out_dir=out_dir,
    )
    facts_md = Path(facts_res["md_path"]).read_text(encoding="utf-8")
    # Anti-anchoring: prior valuation & old summary MUST NOT appear in Stage-1 dossier
    assert "41.23" not in facts_md
    assert "49.87" not in facts_md
    assert "旧估值结论剧透文本" not in facts_md
    # Factual H1 equity bridge MUST appear in Stage-1 dossier for Q3 inheritance
    assert "7200000000" in facts_md
    assert "2026-H1" in facts_md
    assert "Apple" in facts_md

    # Stage-2 prior review MUST contain prior valuation and prior comparison rows
    prior = build_prior_review_pack(tmp_path, "CN:002475", out_dir)
    assert prior is not None
    assert prior["prior_value_range"] == {"low": 41.23, "high": 49.87, "currency": "CNY"}
    assert prior["prior_comparison_rows"][0]["前次假设"] == "良率95%"

    # Sector pack & Stage-0 triage
    sec = build_sector_pack(
        tmp_path,
        "electronics-manufacturing",
        cutoff="2026-12-06T16:00:00+08:00",
        out_dir=out_dir / "sec",
    )
    assert Path(sec["md_path"]).is_file()
    triage = screen_triage(tmp_path, market="cn-a", period="2026-Q3")
    assert triage["missing_target_period"] == ["CN:002475"]
    assert triage["inflection_topics"][0]["topic"] == "electronics-manufacturing"


def test_independent_research_has_no_presumed_track(tmp_path):
    build_facts_dossier(
        tmp_path, None, "HK:09660", "2026-H1", cutoff="2026-12-21", out_dir=tmp_path
    )
    assert json.loads((tmp_path / "dossier-facts.json").read_text())["track"] is None
    assert "筛选轨道：`待定`" in (tmp_path / "dossier-facts.md").read_text()


def test_hkex_statement_sections_skip_contents():
    pages = [
        "目 錄\n財務業績摘要\n管理層討論與分析\n合併損益表\n合併財務狀況表\n合併現金流量表",
        "財務業績摘要",
        "管理層討論與分析",
        "中期簡明合併損益表",
        "中期簡明合併財務狀況表",
        "簡明綜合現金流量表",
        "附註30 關聯方交易",
        "審閱範圍包括中期簡明合併財務狀況表及合併現金流量表。",
    ]
    assert [(s["section_key"], s["start_page"]) for s in detect_sections(pages)] == [
        ("headline_metrics", 2),
        ("mda_guidance", 3),
        ("income_statement", 4),
        ("balance_sheet", 5),
        ("cashflow_statement", 6),
        ("related_party", 7),
    ]


def test_hkex_results_and_convertibles():
    interim = "截至2026年6月30日止六個月的中期業績公告"
    assert classify_filing_title(interim) == ("periodic_h1", False)
    assert classify_filing_title("2025年度业绩公告") == ("periodic_fy", False)
    annual = "(1)截至2025年12月31日止年度的年度業績公告；及(2)內幕消息"
    assert classify_filing_title(annual) == ("periodic_fy", False)
    for prefix in ("延遲刊發", "董事會會議通告及", "補充公告有關"):
        assert classify_filing_title(prefix + interim)[0] != "periodic_h1"
    for title in ("完成發行2027年到期之零息可轉換債券", "修訂可轉換借款協議", "建议发行可换股债券"):
        assert classify_filing_title(title) == ("convertible_financing", False)


def test_classify_filing_title():
    assert classify_filing_title("2026年第三季度报告") == ("periodic_q3", False)
    assert classify_filing_title("2026年第三季度报告摘要") == ("periodic_q3", True)
    assert classify_filing_title("关于2025年度权益分派实施公告") == ("dividend_tax", False)
    assert classify_filing_title("关于2026年半年度报告的更正公告") == ("correction", False)
    assert classify_filing_title("二零二六年中期報告") == ("periodic_h1", False)
    assert classify_filing_title("2025年年度报告（修订版）") == ("periodic_fy", False)


def test_pdf_headline_metrics_handles_parentheses_and_multidigit_columns():
    from trading_os.data import extract_headline_metrics

    pages = [
        "主要会计数据 单位：万元\n"
        "营业收入 12345 9876\n"
        "归属于上市公司股东的净利润 (1,234.56) 500.00\n"
    ]
    hl = extract_headline_metrics(pages)
    assert hl["metrics"]["revenue"]["all_columns"] == [12345.0, 9876.0]
    assert hl["metrics"]["net_profit_parent"]["value"] == -1234.56
