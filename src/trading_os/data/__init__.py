"""Point-in-time 0-token data factory and local research Vault for Trading OS."""

from .dossier import build_facts_dossier, build_prior_review_pack, build_sector_pack
from .fetchers import (
    CninfoFetcher,
    HkexFetcher,
    LiquidityFetcher,
    SseFetcher,
    SzseFetcher,
    classify_filing_title,
    sync_symbol_to_vault,
)
from .pdf_index import detect_sections, extract_headline_metrics, extract_pdf_pages
from .screener import screen_triage
from .vault import ResearchVault

__all__ = [
    "CninfoFetcher",
    "HkexFetcher",
    "LiquidityFetcher",
    "ResearchVault",
    "SseFetcher",
    "SzseFetcher",
    "build_facts_dossier",
    "build_prior_review_pack",
    "build_sector_pack",
    "classify_filing_title",
    "detect_sections",
    "extract_headline_metrics",
    "extract_pdf_pages",
    "screen_triage",
    "sync_symbol_to_vault",
]
