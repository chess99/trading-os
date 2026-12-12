"""核对当前周期轻量交付；--recompute 才执行当前数学模型（支持多进程并行与全量收集）。"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def same(actual, expected):
    if type(actual) in (int, float) and type(expected) in (int, float):
        return (
            math.isfinite(actual)
            and math.isfinite(expected)
            and math.isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-9)
        )
    if isinstance(actual, dict) and isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            same(actual[key], expected[key]) for key in actual
        )
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(
            same(a, b) for a, b in zip(actual, expected, strict=True)
        )
    return type(actual) is type(expected) and actual == expected


def copy_kernels(root: Path, isolated_root: Path) -> None:
    """Copy pure-stdlib research/kernels into isolated_root without symlinks."""
    kernels_dir = root / "research/kernels"
    if not kernels_dir.is_dir():
        return
    if kernels_dir.is_symlink() or not kernels_dir.resolve().is_relative_to(root.resolve()):
        raise ValueError("共享估值内核目录不能是符号链接")
    dest_dir = isolated_root / "research/kernels"
    dest_dir.mkdir(parents=True, exist_ok=True)
    for src in sorted(kernels_dir.rglob("*.py")):
        if "__pycache__" in src.parts:
            continue
        if src.is_symlink() or not src.resolve().is_relative_to(kernels_dir.resolve()):
            raise ValueError("共享估值内核不能包含外部符号链接")
        dest = dest_dir / src.relative_to(kernels_dir)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)


def copy_issuer_inputs(root, isolated_root, symbol, period, target):
    """香港证券可以声明对同一期已登记 A 股发行人源码和输入的依赖。"""
    config = target / f"{period}-input.json"
    if not symbol.startswith("HK:") or not config.is_file():
        return
    data = json.loads(config.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return
    issuer = data.get("issuer_model_symbol")
    legacy_engine = data.get("issuer_engine")
    if issuer is None and legacy_engine is None:
        return
    names = (f"{period}.py", f"{period}-input.json")
    if legacy_engine is not None:
        expected = rf"research/companies/CN/([0-9]{{6}})/models/{re.escape(period)}-engine\.py"
        match = re.fullmatch(expected, legacy_engine) if isinstance(legacy_engine, str) else None
        if issuer is not None or not match:
            raise ValueError(f"{symbol}: 旧式发行人引擎必须指向同一期 A 股模型")
        issuer = f"CN:{match[1]}"
        names = (f"{period}-engine.py",)
    if not isinstance(issuer, str) or not re.fullmatch(r"CN:[0-9]{6}", issuer):
        raise ValueError(f"{symbol}: 无效的共享模型发行人")
    bridge_rel = Path("research/markets/ah-southbound-bridge.json")
    bridge_src = root / bridge_rel
    bridge = json.loads(bridge_src.read_text(encoding="utf-8"))
    if not any(
        pair["aSymbol"] == issuer and pair["hSymbol"] == symbol for pair in bridge["ahPairs"]
    ):
        raise ValueError(f"{symbol}: 共享模型未在 A/H 同一发行人表登记")
    bridge_dest = isolated_root / bridge_rel
    bridge_dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(bridge_src, bridge_dest)
    relative = Path("research", "companies", "CN", issuer[3:], "models")
    destination = isolated_root / relative
    destination.mkdir(parents=True, exist_ok=True)
    for name in names:
        source = root / relative / name
        if (
            source.is_symlink()
            or not source.resolve().is_relative_to(root.resolve())
            or not source.is_file()
        ):
            raise ValueError(f"{symbol}: 缺少同一期可直接读取的发行人模型 {name}")
        shutil.copyfile(source, destination / name)


def _verify_one_row(args: tuple[str, dict, str, bool, int]) -> dict:
    """Top-level picklable worker for verifying one company row."""
    root_str, row, period, recompute, timeout = args
    root = Path(root_str)
    symbol = row["symbol"]
    market, ticker = symbol.split(":", 1)
    directory = root / "research/companies" / market / ticker / "models"
    report = root / row["basis_report_path"]
    if not report.is_file():
        return {"symbol": symbol, "status": "contract_error", "error": f"{symbol}: 正式报告缺失"}
    saved = directory / f"{period}-output.json"
    if not saved.is_file():
        return {
            "symbol": symbol,
            "status": "legacy_contract_gap",
            "error": f"{symbol}: 缺少周期输出文件 {saved.name}",
        }
    try:
        data = json.loads(saved.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "symbol": symbol,
            "status": "contract_error",
            "error": f"{symbol}: 输出 JSON 无效: {exc}",
        }
    if not isinstance(data, dict):
        return {
            "symbol": symbol,
            "status": "contract_error",
            "error": f"{symbol}: 输出 JSON 必须是对象",
        }

    for key, expected in (
        ("symbol", symbol),
        ("report_period", period),
        ("value_range", row.get("value_range")),
        ("return_model", row.get("return_model")),
    ):
        if key not in data or not same(data[key], expected):
            return {
                "symbol": symbol,
                "status": "contract_error",
                "error": f"{symbol}: 当前结果与状态的 {key} 不一致",
            }
    for opt_key in ("scenarios", "capital_return_profile"):
        if opt_key in row and opt_key in data and not same(data[opt_key], row[opt_key]):
            return {
                "symbol": symbol,
                "status": "contract_error",
                "error": f"{symbol}: 当前结果与状态的 {opt_key} 不一致",
            }
    if data["value_range"] is None and not data.get("valuation_note"):
        return {
            "symbol": symbol,
            "status": "legacy_contract_gap",
            "error": f"{symbol}: 空估值必须说明原因",
        }
    if not data.get("return_model_note"):
        return {
            "symbol": symbol,
            "status": "legacy_contract_gap",
            "error": f"{symbol}: 持有人模型必须说明口径或缺口",
        }

    status = "not_run"
    producer = directory / f"{period}.py"
    if data["value_range"] is None and data["return_model"] is None:
        status = "numeric_model_unavailable"
    elif recompute:
        if not producer.is_file():
            return {
                "symbol": symbol,
                "status": "contract_error",
                "error": f"{symbol}: 非空估值缺少当前计算入口",
            }
        try:
            with tempfile.TemporaryDirectory(prefix=f"{period}-{ticker}-") as temporary:
                isolated_root = Path(temporary)
                target = isolated_root / "research/companies" / market / ticker / "models"
                target.mkdir(parents=True)
                shared_io = root / "research/model_io.py"
                if shared_io.is_file():
                    if shared_io.is_symlink():
                        raise ValueError("共享输出适配源码不能是外部链接")
                    shutil.copyfile(shared_io, isolated_root / "research/model_io.py")
                copy_kernels(root, isolated_root)
                for source in directory.rglob("*"):
                    if source.is_file() and source.suffix in {".py", ".json", ".md", ".csv"}:
                        if source.name.endswith(
                            (
                                "-output.json",
                                "-verification.json",
                                "-independent-check.json",
                                "-diagnostics.json",
                            )
                        ):
                            continue
                        if source.is_symlink() or not source.resolve().is_relative_to(
                            directory.resolve()
                        ):
                            raise ValueError(f"{symbol}: 模型依赖不能通过链接读取外部文件")
                        destination = target / source.relative_to(directory)
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(source, destination)
                copy_issuer_inputs(root, isolated_root, symbol, period, target)
                (target / saved.name).unlink(missing_ok=True)
                env = {
                    key: value
                    for key, value in os.environ.items()
                    if key.upper() in {"PATH", "SYSTEMROOT", "TEMP", "TMP", "COMSPEC", "WINDIR"}
                }
                env.update(
                    {
                        "PYTHONHASHSEED": "0",
                        "PYTHONIOENCODING": "utf-8",
                        "PYTHONUTF8": "1",
                        "PYTHONPATH": str(isolated_root),
                    }
                )
                completed = subprocess.run(
                    [sys.executable, "-B", str(target / producer.name)],
                    cwd=target,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=timeout,
                    env=env,
                    check=False,
                )
                if completed.returncode:
                    return {
                        "symbol": symbol,
                        "status": "execution_error",
                        "error": f"{symbol}: 模型执行失败（{completed.returncode}）：{completed.stderr[-2000:]}",
                    }
                generated = target / saved.name
                actual = json.loads(
                    generated.read_text(encoding="utf-8")
                    if generated.exists()
                    else completed.stdout
                )
                for key in ("symbol", "report_period", "value_range", "return_model"):
                    if key not in actual or not same(actual[key], data[key]):
                        return {
                            "symbol": symbol,
                            "status": "recompute_mismatch",
                            "error": f"{symbol}: 模型实际复算的 {key} 不一致",
                        }
                for opt_key in ("scenarios", "capital_return_profile", "information_cutoff"):
                    if opt_key in data or opt_key in actual:
                        if (
                            opt_key not in data
                            or opt_key not in actual
                            or not same(actual[opt_key], data[opt_key])
                        ):
                            return {
                                "symbol": symbol,
                                "status": "recompute_mismatch",
                                "error": f"{symbol}: 模型实际复算的 {opt_key} 不一致",
                            }
                s_diag = data.get("diagnostics")
                a_diag = actual.get("diagnostics")
                if isinstance(s_diag, dict) and isinstance(a_diag, dict):
                    for diag_key in ("discount_rate_audit", "owner_earnings_audit", "cash_release_audit"):
                        if diag_key in s_diag:
                            if diag_key not in a_diag or not same(a_diag[diag_key], s_diag[diag_key]):
                                return {
                                    "symbol": symbol,
                                    "status": "recompute_mismatch",
                                    "error": f"{symbol}: 模型实际复算的 diagnostics.{diag_key} 不一致",
                                }
                status = "recomputed"
        except (
            ValueError,
            KeyError,
            OSError,
            json.JSONDecodeError,
            subprocess.TimeoutExpired,
        ) as exc:
            return {"symbol": symbol, "status": "execution_error", "error": str(exc)}

    return {"symbol": symbol, "status": "ok", "contract": "matched", "numeric_check": status}


def verify(
    root,
    period,
    *,
    recompute=False,
    symbols=None,
    timeout=120,
    workers=1,
    collect_all=False,
):
    root = Path(root).resolve()
    states = []
    for partition in ("cn-a", "hk", "us"):
        path = root / "coverage" / partition / "research_state.jsonl"
        if path.exists():
            states.extend(
                json.loads(line)
                for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            )
    rows = [
        row
        for row in states
        if row.get("report_period") == period and (not symbols or row["symbol"] in symbols)
    ]
    if not rows:
        raise ValueError("目标周期没有已完成研究")

    tasks = [(str(root), row, period, recompute, timeout) for row in rows]
    worker_count = max(1, int(workers))
    if worker_count > 1 and len(tasks) > 1:
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=min(worker_count, len(tasks))
        ) as pool:
            outcomes = list(pool.map(_verify_one_row, tasks))
    else:
        outcomes = [_verify_one_row(task) for task in tasks]

    failures = [item for item in outcomes if item["status"] != "ok"]
    if failures and not collect_all:
        raise ValueError(failures[0]["error"])

    results = [
        {
            "symbol": item["symbol"],
            "contract": item.get("contract", item["status"]),
            "numeric_check": item.get("numeric_check", item["status"]),
            **({"error": item["error"]} if "error" in item else {}),
        }
        for item in outcomes
    ]
    summary = {
        "period": period,
        "contract_checked": len(results),
        "numeric_recomputed": sum(x["numeric_check"] == "recomputed" for x in results),
        "numeric_unavailable": sum(
            x["numeric_check"] == "numeric_model_unavailable" for x in results
        ),
        "failures": len(failures),
        "failure_breakdown": {
            kind: sum(1 for f in failures if f["status"] == kind)
            for kind in sorted({f["status"] for f in failures})
        },
        "results": results,
    }
    return summary


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--period", required=True, help="需要核对的财报周期，例如 2026-Q3")
    parser.add_argument("--symbol", action="append")
    parser.add_argument("--recompute", action="store_true")
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--workers", default="1", help="并发工作进程数，支持整数或 auto")
    parser.add_argument("--collect-all", action="store_true", help="收集全部失败项而非在首错中断")
    args = parser.parse_args()
    workers = os.cpu_count() or 4 if str(args.workers).lower() == "auto" else int(args.workers)
    try:
        result = verify(
            args.root,
            args.period,
            recompute=args.recompute,
            symbols=args.symbol,
            timeout=args.timeout,
            workers=workers,
            collect_all=args.collect_all,
        )
    except (ValueError, KeyError, OSError, subprocess.TimeoutExpired) as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1
    ok = result["failures"] == 0
    print(json.dumps({"ok": ok, **result}, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
