"""Content-addressed, point-in-time SQLite Vault for filings, pages, and sections."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from .pdf_index import detect_sections, extract_headline_metrics, extract_pdf_pages

_SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;

CREATE TABLE IF NOT EXISTS filings (
    filing_id TEXT PRIMARY KEY,
    symbol TEXT NOT NULL,
    market TEXT NOT NULL,
    exchange TEXT NOT NULL,
    exchange_ann_id TEXT NOT NULL,
    doc_type TEXT NOT NULL,
    period_end TEXT,
    title TEXT NOT NULL,
    published_at TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    source_url TEXT NOT NULL,
    supersedes_id TEXT,
    sha256 TEXT,
    page_count INTEGER NOT NULL DEFAULT 0,
    parser_backend TEXT,
    headline_json TEXT,
    is_noise INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'catalog_only',
    UNIQUE(exchange, exchange_ann_id, source_url)
);

CREATE INDEX IF NOT EXISTS idx_filings_symbol_pub ON filings(symbol, published_at);
CREATE INDEX IF NOT EXISTS idx_filings_sha256 ON filings(sha256);

CREATE TABLE IF NOT EXISTS pages (
    sha256 TEXT NOT NULL,
    page_no INTEGER NOT NULL,
    text TEXT NOT NULL,
    PRIMARY KEY (sha256, page_no)
);

CREATE TABLE IF NOT EXISTS sections (
    sha256 TEXT NOT NULL,
    section_key TEXT NOT NULL,
    title TEXT NOT NULL,
    start_page INTEGER NOT NULL,
    end_page INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sections_sha_key ON sections(sha256, section_key);
"""


def _iso_utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_ts(value: str, *, date_only_end_of_day: bool = True) -> datetime:
    text = value.strip()
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        suffix = "T23:59:59+08:00" if date_only_end_of_day else "T00:00:00+08:00"
        return datetime.fromisoformat(f"{text}{suffix}")
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        return dt.replace(
            tzinfo=timezone(datetime.now().astimezone().utcoffset() or timezone.utc.utcoffset(None))
        )
    return dt


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class ResearchVault:
    """Shared local filing vault with content-addressed PDFs and point-in-time query filtering."""

    def __init__(self, vault_dir: Path | str) -> None:
        self.vault_dir = Path(vault_dir)
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        self.blobs_dir = self.vault_dir / "blobs"
        self.blobs_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.vault_dir / "vault.sqlite"
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(_SCHEMA_SQL)
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(filings)").fetchall()}
            if "is_noise" not in cols:
                conn.execute("ALTER TABLE filings ADD COLUMN is_noise INTEGER NOT NULL DEFAULT 0")

    def register_filing(
        self,
        *,
        symbol: str,
        market: str,
        exchange: str,
        exchange_ann_id: str,
        doc_type: str,
        title: str,
        published_at: str,
        source_url: str,
        period_end: str | None = None,
        supersedes_id: str | None = None,
        fetched_at: str | None = None,
        is_noise: bool = False,
    ) -> str:
        """Idempotently register a filing catalog entry before downloading PDF bytes."""
        filing_id = hashlib.sha256(
            f"{exchange}|{exchange_ann_id}|{source_url}".encode("utf-8")
        ).hexdigest()[:24]
        now = fetched_at or _iso_utc_now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO filings (
                    filing_id, symbol, market, exchange, exchange_ann_id, doc_type,
                    period_end, title, published_at, fetched_at, source_url, supersedes_id, is_noise, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'catalog_only')
                ON CONFLICT(exchange, exchange_ann_id, source_url) DO UPDATE SET
                    doc_type=excluded.doc_type,
                    period_end=COALESCE(excluded.period_end, filings.period_end),
                    title=excluded.title,
                    published_at=CASE
                        WHEN filings.exchange != 'LOCAL' THEN filings.published_at
                        ELSE excluded.published_at
                    END,
                    is_noise=excluded.is_noise,
                    supersedes_id=COALESCE(excluded.supersedes_id, filings.supersedes_id)
                """,
                (
                    filing_id,
                    symbol,
                    market,
                    exchange,
                    exchange_ann_id,
                    doc_type,
                    period_end,
                    title,
                    published_at,
                    now,
                    source_url,
                    supersedes_id,
                    int(bool(is_noise)),
                ),
            )
            row = conn.execute(
                "SELECT filing_id FROM filings WHERE exchange=? AND exchange_ann_id=? AND source_url=?",
                (exchange, exchange_ann_id, source_url),
            ).fetchone()
            assert row is not None
            return str(row["filing_id"])

    def has_pdf_for_url(self, source_url: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT sha256 FROM filings WHERE source_url=? AND sha256 IS NOT NULL LIMIT 1",
                (source_url,),
            ).fetchone()
            if row is None or not row["sha256"]:
                return False
            return (self.blobs_dir / f"{row['sha256']}.pdf").is_file()

    def ingest_pdf_bytes(
        self,
        pdf_bytes: bytes,
        *,
        symbol: str,
        market: str,
        exchange: str,
        exchange_ann_id: str,
        doc_type: str,
        title: str,
        published_at: str,
        source_url: str,
        period_end: str | None = None,
        supersedes_id: str | None = None,
        fetched_at: str | None = None,
        is_noise: bool = False,
    ) -> dict[str, Any]:
        """Store PDF bytes by SHA-256, parse pages & sections once, and link filing record."""
        if not pdf_bytes.startswith(b"%PDF"):
            raise ValueError(f"invalid PDF payload for {symbol} ({title})")
        digest = _sha256_bytes(pdf_bytes)
        blob_path = self.blobs_dir / f"{digest}.pdf"
        if not blob_path.is_file():
            fd, tmp_name = tempfile.mkstemp(prefix=f".{digest}.", suffix=".tmp", dir=self.blobs_dir)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(pdf_bytes)
                os.replace(tmp_name, blob_path)
            except Exception:
                Path(tmp_name).unlink(missing_ok=True)
                raise

        filing_id = self.register_filing(
            symbol=symbol,
            market=market,
            exchange=exchange,
            exchange_ann_id=exchange_ann_id,
            doc_type=doc_type,
            title=title,
            published_at=published_at,
            source_url=source_url,
            period_end=period_end,
            supersedes_id=supersedes_id,
            fetched_at=fetched_at,
            is_noise=is_noise,
        )

        with self._connect() as conn:
            existing = conn.execute(
                "SELECT COUNT(*) AS cnt FROM pages WHERE sha256=?",
                (digest,),
            ).fetchone()
            already_parsed = bool(existing and existing["cnt"] > 0)

        backend = "cached"
        if not already_parsed:
            pages, backend = extract_pdf_pages(blob_path)
            sections = detect_sections(pages)
            headline = extract_headline_metrics(pages)
            with self._connect() as conn:
                conn.executemany(
                    "INSERT OR REPLACE INTO pages(sha256, page_no, text) VALUES (?, ?, ?)",
                    [(digest, idx, txt) for idx, txt in enumerate(pages, start=1)],
                )
                conn.execute("DELETE FROM sections WHERE sha256=?", (digest,))
                conn.executemany(
                    "INSERT INTO sections(sha256, section_key, title, start_page, end_page) VALUES (?, ?, ?, ?, ?)",
                    [
                        (digest, s["section_key"], s["title"], s["start_page"], s["end_page"])
                        for s in sections
                    ],
                )
                conn.execute(
                    """
                    UPDATE filings
                    SET sha256=?, page_count=?, parser_backend=?, headline_json=?, status='indexed'
                    WHERE filing_id=?
                    """,
                    (
                        digest,
                        len(pages),
                        backend,
                        json.dumps(headline, ensure_ascii=False),
                        filing_id,
                    ),
                )
            page_count = len(pages)
            section_count = len(sections)
        else:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM pages WHERE sha256=?", (digest,)
                ).fetchone()
                page_count = int(row["cnt"]) if row else 0
                sec_row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM sections WHERE sha256=?", (digest,)
                ).fetchone()
                section_count = int(sec_row["cnt"]) if sec_row else 0
                # Copy headline from any existing indexed filing with same sha256 if available
                other = conn.execute(
                    "SELECT headline_json, parser_backend FROM filings WHERE sha256=? AND headline_json IS NOT NULL LIMIT 1",
                    (digest,),
                ).fetchone()
                headline_json = other["headline_json"] if other else None
                conn.execute(
                    """
                    UPDATE filings
                    SET sha256=?, page_count=?, parser_backend=?, headline_json=COALESCE(headline_json, ?), status='indexed'
                    WHERE filing_id=?
                    """,
                    (
                        digest,
                        page_count,
                        other["parser_backend"] if other else "cached",
                        headline_json,
                        filing_id,
                    ),
                )

        return {
            "filing_id": filing_id,
            "sha256": digest,
            "page_count": page_count,
            "section_count": section_count,
            "parser_backend": backend,
            "deduplicated": already_parsed,
        }

    def ingest_pdf(
        self,
        pdf_path: Path,
        *,
        symbol: str,
        market: str,
        exchange: str,
        exchange_ann_id: str,
        doc_type: str,
        title: str,
        published_at: str,
        source_url: str,
        period_end: str | None = None,
        supersedes_id: str | None = None,
        is_noise: bool = False,
    ) -> dict[str, Any]:
        return self.ingest_pdf_bytes(
            Path(pdf_path).read_bytes(),
            symbol=symbol,
            market=market,
            exchange=exchange,
            exchange_ann_id=exchange_ann_id,
            doc_type=doc_type,
            title=title,
            published_at=published_at,
            source_url=source_url,
            period_end=period_end,
            supersedes_id=supersedes_id,
            is_noise=is_noise,
        )

    def ingest_local_directory(
        self,
        symbol: str,
        directory: Path,
        *,
        default_published_at: str,
        market: str = "cn-a",
        exchange: str = "LOCAL",
    ) -> list[dict[str, Any]]:
        """Bulk ingest local PDF files (e.g. existing tmp/ caches) with zero network calls."""
        from .fetchers import classify_filing_title

        folder = Path(directory)
        results: list[dict[str, Any]] = []
        for pdf_file in sorted(folder.glob("*.pdf")):
            stem = pdf_file.stem
            doc_type, is_noise = classify_filing_title(stem)
            if doc_type == "other":
                low = stem.lower()
                if "q3" in low or "三季" in low:
                    doc_type = "periodic_q3"
                elif "h1" in low or "半年" in low or "中期" in low:
                    doc_type = "periodic_h1"
                elif "q1" in low or "一季" in low:
                    doc_type = "periodic_q1"
                elif "fy" in low or "年报" in low or "年度" in low:
                    doc_type = "periodic_fy"
            res = self.ingest_pdf(
                pdf_file,
                symbol=symbol,
                market=market,
                exchange=exchange,
                exchange_ann_id=f"local:{symbol}:{pdf_file.name}",
                doc_type=doc_type,
                title=pdf_file.stem,
                published_at=default_published_at,
                source_url=f"file://{pdf_file.resolve()}",
                is_noise=is_noise,
            )
            results.append({"file": pdf_file.name, **res})
        return results

    def list_filings(
        self,
        symbol: str,
        *,
        cutoff: str | None = None,
        doc_types: Sequence[str] | None = None,
        indexed_only: bool = False,
    ) -> list[dict[str, Any]]:
        """List filings for symbol strictly respecting published_at <= cutoff."""
        cutoff_dt = _parse_ts(cutoff) if cutoff else None
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM filings WHERE symbol=? ORDER BY published_at DESC, filing_id ASC",
                (symbol,),
            ).fetchall()
        items: list[dict[str, Any]] = []
        superseded_ids: set[str] = set()
        for row in rows:
            if cutoff_dt is not None and _parse_ts(row["published_at"]) > cutoff_dt:
                continue
            if doc_types and row["doc_type"] not in doc_types:
                continue
            if indexed_only and row["status"] != "indexed":
                continue
            if row["supersedes_id"]:
                superseded_ids.add(row["supersedes_id"])
            item = dict(row)
            item["is_noise"] = bool(item.get("is_noise"))
            if item.get("headline_json"):
                item["headline"] = json.loads(item["headline_json"])
            item.pop("headline_json", None)
            items.append(item)
        for item in items:
            item["is_superseded"] = item["filing_id"] in superseded_ids
        return items

    def get_sections(self, sha256: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT section_key, title, start_page, end_page FROM sections WHERE sha256=? ORDER BY start_page ASC",
                (sha256,),
            ).fetchall()
        return [dict(r) for r in rows]

    def query_pages(
        self,
        symbol: str,
        *,
        cutoff: str,
        doc_type: str | None = None,
        section: str | None = None,
        keywords: Sequence[str] | None = None,
        pages: Sequence[int] | None = None,
        include_neighbors: bool = True,
        max_chars: int = 6000,
    ) -> dict[str, Any]:
        """Search and return bounded verbatim pages with exact citations (Chinese-safe substring recall)."""
        filings = self.list_filings(
            symbol,
            cutoff=cutoff,
            doc_types=[doc_type] if doc_type else None,
            indexed_only=True,
        )
        if not filings:
            return {"symbol": symbol, "cutoff": cutoff, "matches": [], "total_chars": 0}

        kw_list = [k.strip() for k in (keywords or []) if k and k.strip()]
        scored_hits: list[tuple[float, dict[str, Any], int, str]] = []

        with self._connect() as conn:
            for filing in filings:
                sha = filing["sha256"]
                if not sha:
                    continue
                target_pages: set[int] | None = set(pages) if pages else None
                if section:
                    sec_rows = conn.execute(
                        "SELECT start_page, end_page FROM sections WHERE sha256=? AND (section_key=? OR title LIKE ?)",
                        (sha, section, f"%{section}%"),
                    ).fetchall()
                    sec_pages: set[int] = set()
                    for sr in sec_rows:
                        for p in range(sr["start_page"], sr["end_page"] + 1):
                            sec_pages.add(p)
                    target_pages = sec_pages if target_pages is None else (target_pages & sec_pages)
                    if not target_pages and not kw_list:
                        continue

                page_rows = conn.execute(
                    "SELECT page_no, text FROM pages WHERE sha256=? ORDER BY page_no ASC",
                    (sha,),
                ).fetchall()
                page_map = {int(r["page_no"]): str(r["text"]) for r in page_rows}

                for page_no, text in page_map.items():
                    if target_pages is not None and page_no not in target_pages:
                        continue
                    score = 0.0
                    matched_kws: list[str] = []
                    if kw_list:
                        lower_text = text.lower()
                        for kw in kw_list:
                            cnt = lower_text.count(kw.lower())
                            if cnt > 0:
                                matched_kws.append(kw)
                                score += 10.0 + min(cnt, 5)
                        if not matched_kws:
                            continue
                    else:
                        score = 1.0
                    if section and target_pages is not None and page_no in target_pages:
                        score += 5.0
                    scored_hits.append((score, filing, page_no, text))

        scored_hits.sort(key=lambda item: (-item[0], item[1]["published_at"], item[2]))

        # Expand optional neighbors while respecting max_chars hard budget
        selected_keys: set[tuple[str, int]] = set()
        matches: list[dict[str, Any]] = []
        used_chars = 0

        with self._connect() as conn:
            for score, filing, page_no, _text in scored_hits:
                candidate_pages = [page_no]
                if include_neighbors and (kw_list or pages):
                    if page_no > 1:
                        candidate_pages.append(page_no - 1)
                    candidate_pages.append(page_no + 1)
                for pno in candidate_pages:
                    key = (filing["filing_id"], pno)
                    if key in selected_keys:
                        continue
                    row = conn.execute(
                        "SELECT text FROM pages WHERE sha256=? AND page_no=?",
                        (filing["sha256"], pno),
                    ).fetchone()
                    if row is None:
                        continue
                    txt = re.sub(r"\n{3,}", "\n\n", str(row["text"]).strip())
                    if not txt:
                        continue
                    remaining = max_chars - used_chars
                    if remaining <= 120:
                        break
                    if len(txt) > remaining:
                        txt = txt[: remaining - 20].rstrip() + "\n...[truncated]"
                    selected_keys.add(key)
                    used_chars += len(txt)
                    matches.append(
                        {
                            "filing_id": filing["filing_id"],
                            "doc_type": filing["doc_type"],
                            "title": filing["title"],
                            "published_at": filing["published_at"],
                            "source_url": filing["source_url"],
                            "page_no": pno,
                            "score": round(score, 2),
                            "text": txt,
                        }
                    )
                if max_chars - used_chars <= 120:
                    break

        return {
            "symbol": symbol,
            "cutoff": cutoff,
            "match_count": len(matches),
            "total_chars": used_chars,
            "matches": matches,
        }

    def stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            filings_cnt = conn.execute("SELECT COUNT(*) FROM filings").fetchone()[0]
            indexed_cnt = conn.execute(
                "SELECT COUNT(*) FROM filings WHERE status='indexed'"
            ).fetchone()[0]
            unique_blobs = conn.execute(
                "SELECT COUNT(DISTINCT sha256) FROM filings WHERE sha256 IS NOT NULL"
            ).fetchone()[0]
            pages_cnt = conn.execute("SELECT COUNT(*) FROM pages").fetchone()[0]
            sections_cnt = conn.execute("SELECT COUNT(*) FROM sections").fetchone()[0]
            symbols_cnt = conn.execute("SELECT COUNT(DISTINCT symbol) FROM filings").fetchone()[0]
        blob_bytes = sum(p.stat().st_size for p in self.blobs_dir.glob("*.pdf") if p.is_file())
        db_bytes = self.db_path.stat().st_size if self.db_path.is_file() else 0
        return {
            "vault_dir": str(self.vault_dir),
            "symbols": int(symbols_cnt),
            "filings": int(filings_cnt),
            "indexed_filings": int(indexed_cnt),
            "unique_pdfs": int(unique_blobs),
            "pages": int(pages_cnt),
            "sections": int(sections_cnt),
            "blob_bytes": int(blob_bytes),
            "db_bytes": int(db_bytes),
        }
