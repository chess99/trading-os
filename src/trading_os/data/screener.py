"""Stage-0 0-token quantitative & governance triage across pools, industries, and A/H bridges."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def screen_triage(
    root: Path,
    *,
    market: str = "cn-a",
    period: str | None = None,
) -> dict[str, Any]:
    """Run deterministic 0-token portfolio & coverage triage without touching LLM tokens."""
    root = Path(root)
    pool_path = root / f"screening/{market}/value-quality/pool.json"
    pool_data = (
        json.loads(pool_path.read_text(encoding="utf-8"))
        if pool_path.is_file()
        else {"companies": []}
    )
    pool_companies = pool_data.get("companies", [])
    pool_map = {c["symbol"]: c for c in pool_companies}

    states = {r["symbol"]: r for r in _read_jsonl(root / f"coverage/{market}/research_state.jsonl")}

    pub_path = root / "research/publications.json"
    inflection_topics: list[dict[str, Any]] = []
    if pub_path.is_file():
        pubs = json.loads(pub_path.read_text(encoding="utf-8"))
        latest_by_topic: dict[str, dict[str, Any]] = {}
        for doc in pubs.get("documents", []):
            if doc.get("kind") == "industry" and doc.get("status") == "published":
                topic = doc.get("topic")
                prev = latest_by_topic.get(topic)
                doc_dt = str(
                    doc.get("publishedOn") or doc.get("publishedAt") or doc.get("version") or ""
                )
                prev_dt = (
                    str(
                        prev.get("publishedOn")
                        or prev.get("publishedAt")
                        or prev.get("version")
                        or ""
                    )
                    if prev
                    else ""
                )
                if prev is None or doc_dt > prev_dt:
                    latest_by_topic[topic] = doc
        for topic, doc in sorted(latest_by_topic.items()):
            st = doc.get("industryState") or {}
            if st.get("inflectionCandidate"):
                inflection_topics.append(
                    {
                        "topic": topic,
                        "title": doc.get("title") or doc.get("summary"),
                        "cycleStage": st.get("cycleStage"),
                        "keyDrivers": st.get("keyDrivers", []),
                    }
                )

    missing_period: list[str] = []
    missing_scenarios: list[str] = []
    missing_decision_profile: list[str] = []
    high_risk_watchlist: list[dict[str, Any]] = []

    for symbol, company in sorted(pool_map.items()):
        st = states.get(symbol)
        if not st or (period and st.get("report_period") != period):
            missing_period.append(symbol)
        if st:
            if not st.get("scenarios"):
                missing_scenarios.append(symbol)
            dp = st.get("decision_profile")
            if not dp:
                missing_decision_profile.append(symbol)
            elif dp.get("downside_risk") == "high" or dp.get("predictability") == "low":
                high_risk_watchlist.append(
                    {
                        "symbol": symbol,
                        "name": company.get("name"),
                        "track": dp.get("track"),
                        "downside_risk": dp.get("downside_risk"),
                        "predictability": dp.get("predictability"),
                    }
                )

    bridge_path = root / "research/markets/ah-southbound-bridge.json"
    ah_overlap: list[dict[str, str]] = []
    if bridge_path.is_file():
        bridge = json.loads(bridge_path.read_text(encoding="utf-8"))
        cn_pool_syms = (
            set(
                c["symbol"]
                for c in json.loads(
                    (root / "screening/cn-a/value-quality/pool.json").read_text(encoding="utf-8")
                ).get("companies", [])
            )
            if (root / "screening/cn-a/value-quality/pool.json").is_file()
            else set()
        )
        hk_pool_syms = (
            set(
                c["symbol"]
                for c in json.loads(
                    (root / "screening/hk/value-quality/pool.json").read_text(encoding="utf-8")
                ).get("companies", [])
            )
            if (root / "screening/hk/value-quality/pool.json").is_file()
            else set()
        )
        for pair in bridge.get("ahPairs", []):
            if pair.get("aSymbol") in cn_pool_syms and pair.get("hSymbol") in hk_pool_syms:
                ah_overlap.append(
                    {
                        "aSymbol": pair["aSymbol"],
                        "hSymbol": pair["hSymbol"],
                        "name": pair.get("name", ""),
                    }
                )

    return {
        "market": market,
        "target_period": period,
        "pool_count": len(pool_map),
        "inflection_topics": inflection_topics,
        "missing_target_period": missing_period,
        "missing_scenarios": missing_scenarios,
        "missing_decision_profile": missing_decision_profile,
        "high_risk_attention_count": len(high_risk_watchlist),
        "high_risk_attention": high_risk_watchlist[:30],
        "ah_dual_pool_overlap": ah_overlap,
    }
