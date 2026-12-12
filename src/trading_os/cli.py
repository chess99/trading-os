from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, is_dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Mapping, Sequence, TextIO

from .industry_catalog import industry_catalog
from .research_assets.research_flow import (
    MANUAL_REWRITE_TRIGGER,
    PERIODIC_TRIGGER,
    CompanyRef,
    ResearchFlow,
    ResearchFlowError,
    ResearchRequest,
    ResearchResult,
    ReturnModel,
    ValueRange,
    _report_period,
)
from .screening_pool import TIERS, TRACKS, QualityPoolStore


def _add_input(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--input", required=True, help="JSON/JSONL 文件；用 - 读取标准输入")


def _add_at(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--at", help="带时区的 ISO 时间；省略时使用当前时间")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="trading_os",
        description="跨市场财报周期研究工作流",
    )
    parser.add_argument("--root", default=".", help="仓库根目录（默认当前目录）")
    parser.add_argument(
        "--market", dest="research_market", choices=("cn-a", "hk", "us"), default="cn-a"
    )
    commands = parser.add_subparsers(dest="command", required=True)

    status = commands.add_parser("status", help="查看研究状态和当前任务计数")
    status.set_defaults(handler=_status)
    validate = commands.add_parser("validate", help="只读校验状态、周期队列和报告")
    validate.set_defaults(handler=_validate)

    industry = commands.add_parser("industry", help="查阅产业框架和检查细分行业覆盖")
    industry_commands = industry.add_subparsers(dest="industry_command", required=True)
    industry_commands.add_parser("list", help="列出产业专题及未分类公司").set_defaults(
        handler=_industry_list
    )
    industry_commands.add_parser("validate", help="校验现有细分行业的框架路由").set_defaults(
        handler=_industry_validate
    )

    quality_pool = commands.add_parser(
        "quality-pool", help="维护财报周期排期所使用的动态重点跟踪池"
    )
    quality_pool.add_argument(
        "--market",
        choices=("cn-a", "hk", "us"),
        default=argparse.SUPPRESS,
        help="独立维护各市场质量池",
    )
    quality_pool_commands = quality_pool.add_subparsers(dest="quality_pool_command", required=True)
    quality_pool_status = quality_pool_commands.add_parser("status", help="查看当前池计数")
    quality_pool_status.set_defaults(handler=_quality_pool_status)
    quality_pool_validate = quality_pool_commands.add_parser(
        "validate", help="只读校验当前池和可读投影"
    )
    quality_pool_validate.set_defaults(handler=_quality_pool_validate)
    quality_pool_replace = quality_pool_commands.add_parser(
        "replace", help="用完整快照原子替换当前池"
    )
    _add_input(quality_pool_replace)
    quality_pool_replace.set_defaults(handler=_quality_pool_replace)
    quality_pool_rebuild = quality_pool_commands.add_parser(
        "rebuild", help="只从已保存名单重建可读投影"
    )
    quality_pool_rebuild.set_defaults(handler=_quality_pool_rebuild)
    quality_pool_list = quality_pool_commands.add_parser("list", help="列出当前池")
    freeze = quality_pool_commands.add_parser("freeze-period", help="保存本轮完整筛选名单")
    freeze.add_argument("--period", required=True)
    freeze.set_defaults(handler=_quality_pool_freeze)
    quality_pool_list.add_argument("--period", help="查看指定周期留存的入选名单")
    quality_pool_list.add_argument("--tier", choices=TIERS)
    quality_pool_list.add_argument("--track", choices=TRACKS, help="按筛选轨道筛选（compounder / inflection_growth）")
    quality_pool_list.set_defaults(handler=_quality_pool_list)

    universe = commands.add_parser("universe", help="维护全市场证券清单")
    universe_commands = universe.add_subparsers(dest="universe_command", required=True)
    register = universe_commands.add_parser("register", help="登记证券，已有判断不会被覆盖")
    _add_input(register)
    _add_at(register)
    register.set_defaults(handler=_universe_register)
    sync = universe_commands.add_parser(
        "sync", help="用完整证券快照同步 active/inactive，保留已有研究历史"
    )
    _add_input(sync)
    _add_at(sync)
    sync.set_defaults(handler=_universe_sync)

    research = commands.add_parser("research", help="管理单公司端到端研究任务")
    research.add_argument(
        "--market", dest="research_market", choices=("cn-a", "hk", "us"), default=argparse.SUPPRESS
    )
    research_commands = research.add_subparsers(dest="research_command", required=True)
    enqueue_period = research_commands.add_parser(
        "enqueue-period", help="为动态重点跟踪池创建一个财报周期的研究任务"
    )
    enqueue_period.add_argument(
        "--disclosures", help="已披露财报清单JSON；按目标周期选择有资料的公司"
    )
    enqueue_period.add_argument("--period", required=True, help="YYYY-FY/Q1/H1/Q3")
    enqueue_period.add_argument("--selection-period", help="指定本次派发采用的筛选名单")
    enqueue_period.add_argument("--tier", choices=TIERS, help="只安排指定质量层，省略时安排全池")
    _add_at(enqueue_period)
    enqueue_period.set_defaults(handler=_research_enqueue_period)
    enqueue_latest = research_commands.add_parser(
        "enqueue-latest", help="按已披露财务期末选择最新槽位"
    )
    _add_input(enqueue_latest)
    enqueue_latest.add_argument("--selection-period", help="筛选轮次，默认最近结束的自然季度")
    _add_at(enqueue_latest)
    enqueue_latest.add_argument("--apply", action="store_true", help="写入研究队列；默认只预览")
    enqueue_latest.set_defaults(handler=_research_enqueue_latest)
    independent = research_commands.add_parser("enqueue-company", help="为指定证券独立安排研究")
    independent.add_argument("--period", required=True)
    _add_input(independent)
    _add_at(independent)
    independent.set_defaults(handler=_research_enqueue_company)
    enqueue_rewrite = research_commands.add_parser(
        "enqueue-rewrite", help="显式创建最新财报周期的人工重写任务"
    )
    _add_input(enqueue_rewrite)
    enqueue_rewrite.add_argument("--period", required=True, help="要重写的最新财报周期")
    enqueue_rewrite.add_argument("--batch-id", required=True, help="本次人工重写批次")
    _add_at(enqueue_rewrite)
    enqueue_rewrite.set_defaults(handler=_research_enqueue_rewrite)
    next_tasks = research_commands.add_parser("next", help="取下一批公司，数量由调用者决定")
    next_tasks.add_argument("--limit", required=True, type=int)
    next_tasks.add_argument(
        "--trigger-kind",
        choices=(PERIODIC_TRIGGER, MANUAL_REWRITE_TRIGGER),
        help="只领取财报周期或人工重写任务",
    )
    next_tasks.add_argument(
        "--from-end",
        action="store_true",
        help="从队列尾部领取，便于与从队首运行的其他协调器避让",
    )
    _add_at(next_tasks)
    next_tasks.set_defaults(handler=_research_next)
    start = research_commands.add_parser("start", help="按任务 ID 精确领取一个排队任务")
    start.add_argument("task_id")
    _add_at(start)
    start.set_defaults(handler=_research_start)
    requeue = research_commands.add_parser("requeue", help="显式恢复被中断的任务")
    requeue.add_argument("task_id")
    requeue.set_defaults(handler=_research_requeue)
    complete = research_commands.add_parser("complete", help="写入 worker 的一次最终结果")
    _add_input(complete)
    complete.add_argument("--task-id", help="覆盖输入文件中由 research next 返回的 task_id")
    complete.add_argument("--lease-id", help="任务租约校验码，防止迟到 worker 覆盖")
    complete.add_argument("--require-lease", action="store_true", help="强制要求匹配任务租约")
    complete.add_argument("--expected-spec-revision", help="期望的规范修订哈希")
    _add_at(complete)
    complete.set_defaults(handler=_research_complete)

    preflight_cmd = research_commands.add_parser("preflight", help="执行本地门禁校验、隔离复算并打包候选")
    preflight_cmd.add_argument("--work-dir", required=True, help="单公司工作目录")
    preflight_cmd.add_argument("--task-id", help="任务 ID")
    preflight_cmd.add_argument("--lease-id", help="任务租约校验码")
    _add_at(preflight_cmd)
    preflight_cmd.add_argument("--pack", action="store_true", help="通过后打包 candidate.json 与 report.md")
    preflight_cmd.add_argument("--strict-urls", action="store_true", help="要求 source_urls 全部在 Vault 登记")
    preflight_cmd.add_argument("--no-recompute", action="store_true", help="跳过模型隔离复算")
    preflight_cmd.add_argument("--refresh-model", action="store_true", help="重跑模型生成 output.json")
    preflight_cmd.set_defaults(handler=_research_preflight)

    compile_cmd = research_commands.add_parser("compile", help="将 narrative.md + meta.json + output.json 编译为正式报告")
    compile_cmd.add_argument("--work-dir", required=True, help="单公司工作目录")
    compile_cmd.set_defaults(handler=_research_compile)

    complete_batch_cmd = research_commands.add_parser("complete-batch", help="单次锁内批量原子写入已验收结果")
    _add_input(complete_batch_cmd)
    complete_batch_cmd.add_argument("--expected-spec-revision", help="期望的规范修订哈希")
    _add_at(complete_batch_cmd)
    complete_batch_cmd.set_defaults(handler=_research_complete_batch)

    vault_cmd = commands.add_parser("vault", help="查询时点感知本地财报与公告 Vault")
    vault_sub = vault_cmd.add_subparsers(dest="vault_command", required=True)
    vault_stats = vault_sub.add_parser("stats", help="查看 Vault 统计信息")
    vault_stats.add_argument("--vault-dir", default=".cache/vault", help="Vault 目录")
    vault_stats.set_defaults(handler=_vault_stats)
    vault_query = vault_sub.add_parser("query", help="按章节或关键词检索带页码原页")
    vault_query.add_argument("symbol", help="证券代码，例如 CN:002475")
    vault_query.add_argument("--vault-dir", default=".cache/vault", help="Vault 目录")
    vault_query.add_argument("--cutoff", required=True, help="信息截止 ISO 时间或日期")
    vault_query.add_argument("--doc-type", help="文档类型，如 periodic_fy / periodic_h1 / periodic_q3")
    vault_query.add_argument("--section", help="章节键或标题关键词")
    vault_query.add_argument("--keywords", help="逗号分隔的检索关键词")
    vault_query.add_argument("--pages", help="逗号分隔的指定页码")
    vault_query.add_argument("--max-chars", type=int, default=6000, help="返回字符预算上限")
    vault_query.add_argument("--no-neighbors", action="store_true", help="不附带相邻前后页")
    vault_query.set_defaults(handler=_vault_query)

    data_cmd = commands.add_parser("data", help="0-token 机构数据工程：抓取、入库、Dossier 与分诊")
    data_sub = data_cmd.add_subparsers(dest="data_command", required=True)
    data_sync = data_sub.add_parser("sync", help="同步交易所公告目录与定期报告至 Vault")
    data_sync.add_argument("symbol")
    data_sync.add_argument("--vault-dir", default=".cache/vault")
    data_sync.add_argument("--start-date", required=True)
    data_sync.add_argument("--cutoff", required=True)
    data_sync.add_argument("--no-pdfs", action="store_true")
    data_sync.set_defaults(handler=_data_sync)

    data_ingest = data_sub.add_parser("ingest-local", help="零网络导入本地目录 PDF 至 Vault")
    data_ingest.add_argument("symbol")
    data_ingest.add_argument("--dir", required=True, help="本地 PDF 所在目录")
    data_ingest.add_argument("--vault-dir", default=".cache/vault")
    data_ingest.add_argument("--published-at", required=True, help="默认披露时间")
    data_ingest.set_defaults(handler=_data_ingest_local)

    data_dossier = data_sub.add_parser("dossier", help="生成两阶段防锚定单公司 Dossier")
    data_dossier.add_argument("symbol")
    data_dossier.add_argument("--period", required=True)
    data_dossier.add_argument("--cutoff", required=True)
    data_dossier.add_argument("--out-dir", required=True)
    data_dossier.add_argument("--vault-dir", default=".cache/vault")
    data_dossier.set_defaults(handler=_data_dossier)

    data_sector = data_sub.add_parser("sector-pack", help="生成同赛道共享协作底稿")
    data_sector.add_argument("topic", help="标准行业主题 ID")
    data_sector.add_argument("--cutoff", required=True)
    data_sector.add_argument("--out-dir", required=True)
    data_sector.set_defaults(handler=_data_sector_pack)

    data_triage = data_sub.add_parser("triage", help="0-token 全市场池与结构化缺口分诊")
    data_triage.add_argument("--market", choices=("cn-a", "hk"), default="cn-a")
    data_triage.add_argument("--period", help="目标财报周期")
    data_triage.set_defaults(handler=_data_triage)

    batch_cmd = commands.add_parser("batch", help="高并发赛道编排与批量门禁校验")
    batch_sub = batch_cmd.add_subparsers(dest="batch_command", required=True)
    batch_prep = batch_sub.add_parser("prepare", help="并发准备赛道 Pack 与单公司 Dossier")
    batch_prep.add_argument("--market", choices=("cn-a", "hk"), default="cn-a")
    batch_prep.add_argument("--period", required=True)
    batch_prep.add_argument("--cutoff", required=True)
    batch_prep.add_argument("--work-root", required=True)
    batch_prep.add_argument("--vault-dir", default=".cache/vault")
    batch_prep.add_argument("--symbols", help="逗号分隔证券列表；省略时用 --from-queue")
    batch_prep.add_argument("--from-queue", action="store_true")
    batch_prep.add_argument("--fetch-online", action="store_true")
    batch_prep.add_argument("--fetch-liquidity", action="store_true")
    batch_prep.add_argument("--local-source-root", help="本地已有按代码分目录的 PDF 根目录")
    batch_prep.add_argument("--workers", type=int, default=8)
    batch_prep.set_defaults(handler=_batch_prepare)

    batch_ver = batch_sub.add_parser("verify", help="并发对工作目录执行 preflight 并生成 IC 汇总")
    batch_ver.add_argument("--market", choices=("cn-a", "hk"), default="cn-a")
    batch_ver.add_argument("--work-root", required=True)
    batch_ver.add_argument("--workers", type=int, default=8)
    batch_ver.add_argument("--no-pack", action="store_true")
    batch_ver.add_argument("--strict-urls", action="store_true")
    batch_ver.set_defaults(handler=_batch_verify)

    return parser


def _load(path: str, stdin: TextIO) -> tuple[Any, Path | None]:
    if path == "-":
        text = stdin.read()
        source = None
    else:
        source = Path(path)
        text = source.read_text(encoding="utf-8")
    if not text.strip():
        raise ValueError("输入文件为空")
    try:
        return json.loads(text), source
    except json.JSONDecodeError as object_error:
        rows: list[Any] = []
        try:
            for line in text.splitlines():
                if line.strip():
                    rows.append(json.loads(line))
        except json.JSONDecodeError:
            raise object_error from None
        return rows, source


def _records(payload: Any, key: str) -> list[Mapping[str, Any]]:
    if isinstance(payload, list):
        records = payload
    elif isinstance(payload, dict) and key in payload:
        records = payload[key]
    else:
        raise ValueError(f"输入应为数组或包含 {key!r} 数组的对象")
    if not isinstance(records, list) or not all(isinstance(item, dict) for item in records):
        raise ValueError(f"{key} 必须是对象数组")
    return records


_RETIRED_PRICE_FIELDS = frozenset({"price_levels", "price_monitor", "buy_below", "rearm_above"})
_RETIRED_DYNAMIC_RETURN_FIELDS = frozenset(
    {
        "expected_annual_return",
        "expected_irr",
        "current_irr",
        "irr",
        "year_3_irr",
        "year_5_irr",
    }
)


def _reject_retired_price_fields(payload: Mapping[str, Any]) -> None:
    present = sorted(_RETIRED_PRICE_FIELDS.intersection(payload))
    if present:
        raise ValueError("证券价格不再是研究触发器；请删除已退役字段：" + ", ".join(present))


def _reject_retired_dynamic_return_fields(payload: Mapping[str, Any]) -> None:
    present = sorted(_RETIRED_DYNAMIC_RETURN_FIELDS.intersection(payload))
    if present:
        raise ValueError(
            "动态回报只能由展示层使用实时价格现场计算；请删除字段：" + ", ".join(present)
        )


def _research_result(payload: Mapping[str, Any]) -> ResearchResult:
    _reject_retired_price_fields(payload)
    _reject_retired_dynamic_return_fields(payload)
    raw_range = payload.get("value_range")
    value_range = None
    if raw_range is not None:
        if not isinstance(raw_range, dict):
            raise ValueError("value_range 必须是包含 low/high/currency 的对象")
        value_range = ValueRange(
            low=raw_range["low"],
            high=raw_range["high"],
            currency=raw_range.get("currency", "CNY"),
        )
    raw_return_model = payload.get("return_model")
    return_model = None
    if raw_return_model is not None:
        if not isinstance(raw_return_model, dict):
            raise ValueError("return_model 必须是对象或 null")
        expected_fields = {
            "schema_version",
            "method",
            "currency",
            "model_as_of",
            "base_case_distributions_per_share",
            "base_case_terminal_equity_value_range_per_share",
        }
        if set(raw_return_model) != expected_fields:
            raise ValueError("return_model 字段不符合 version 1 合同")
        return_model = ReturnModel(
            schema_version=raw_return_model["schema_version"],
            method=raw_return_model["method"],
            currency=raw_return_model["currency"],
            model_as_of=raw_return_model["model_as_of"],
            base_case_distributions_per_share=(
                raw_return_model["base_case_distributions_per_share"]
            ),
            base_case_terminal_equity_value_range_per_share=(
                raw_return_model["base_case_terminal_equity_value_range_per_share"]
            ),
        )
    return ResearchResult(
        symbol=payload["symbol"],
        name=payload.get("name"),
        outcome=payload["outcome"],
        summary=payload["summary"],
        key_logic=payload.get("key_logic") or (),
        risks=payload.get("risks") or (),
        value_range=value_range,
        source_urls=payload.get("source_urls") or (),
        information_cutoff=payload["information_cutoff"],
        report_period=payload["report_period"],
        report_markdown=payload.get("report_markdown"),
        financial_basis=payload.get("financial_basis"),
        security_basis=payload.get("security_basis"),
        valuation_note=payload.get("valuation_note"),
        return_model=return_model,
        return_model_note=payload.get("return_model_note"),
        decision_profile=payload.get("decision_profile"),
        scenarios=payload.get("scenarios"),
        capital_return_profile=payload.get("capital_return_profile"),
    )


def _jsonable(value: Any) -> Any:
    if is_dataclass(value):
        return _jsonable(asdict(value))
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return value.as_posix()
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def _emit(payload: Any, stream: TextIO) -> None:
    stream.write(json.dumps(_jsonable(payload), ensure_ascii=False, sort_keys=True) + "\n")


def _flow(args: argparse.Namespace) -> ResearchFlow:
    return ResearchFlow(Path(args.root), market=args.research_market)


def _status(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    del stdin
    return asdict(_flow(args).status())


def _validate(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    del stdin
    return {"ok": True, "status": asdict(_flow(args).validate())}


def _industry_list(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    del stdin
    return industry_catalog(Path(args.root))


def _industry_validate(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    del stdin
    return {"ok": True, **industry_catalog(Path(args.root), require_complete=True)}


def _quality_pool(args: argparse.Namespace) -> QualityPoolStore:
    return QualityPoolStore(Path(args.root), getattr(args, "market", args.research_market))


def _quality_pool_status(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    del stdin
    store = _quality_pool(args)
    pool = store.read()
    return {**pool.status(), "projection_current": store.projection_current(pool)}


def _quality_pool_validate(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    del stdin
    return {
        "ok": True,
        "status": {
            **_quality_pool(args).validate().status(),
            "projection_current": True,
        },
    }


def _quality_pool_replace(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    payload, _ = _load(args.input, stdin)
    store = _quality_pool(args)
    result = store.replace(payload)
    return {
        "pool_path": store.pool_path.relative_to(store.root).as_posix(),
        "current_path": store.current_path.relative_to(store.root).as_posix(),
        **result.pool.status(),
        "committed": True,
        "projection_current": result.projection_current,
        "warning": result.warning,
    }


def _quality_pool_list(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    del stdin
    store = _quality_pool(args)
    wanted_track = getattr(args, "track", None)
    if args.period:
        selection = store.read_selection(args.period)
        members = [c for c in selection.companies if args.tier is None or c.tier == args.tier]
        if wanted_track is not None:
            track_by_symbol = {
                c.symbol: (c.track or "compounder") for c in store.read().companies
            }
            members = [
                c for c in members if track_by_symbol.get(c.symbol, "compounder") == wanted_track
            ]
        return {**asdict(selection), "companies": members, "count": len(members)}
    pool = store.read()
    companies = [
        company
        for company in pool.companies
        if (args.tier is None or company.tier == args.tier)
        and (wanted_track is None or (company.track or "compounder") == wanted_track)
    ]
    return {
        "count": len(companies),
        "companies": companies,
        "projection_current": store.projection_current(pool),
    }


def _quality_pool_freeze(args, stdin):
    selection = _quality_pool(args).freeze_selection(args.period)
    return {
        "market": selection.market,
        "period": selection.period,
        "pool_as_of": selection.pool_as_of,
        "count": len(selection.companies),
    }


def _quality_pool_rebuild(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    del stdin
    return {"ok": True, **_quality_pool(args).rebuild().status(), "projection_current": True}


def _universe_register(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    payload, _ = _load(args.input, stdin)
    companies = [
        CompanyRef(symbol=item["symbol"], name=item.get("name"))
        for item in _records(payload, "companies")
    ]
    flow = _flow(args)
    added = flow.register_universe(companies, at=args.at)
    return {"added": added, "companies": flow.status().companies}


def _universe_sync(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    payload, _ = _load(args.input, stdin)
    companies = [
        CompanyRef(symbol=item["symbol"], name=item.get("name"))
        for item in _records(payload, "companies")
    ]
    return _jsonable(_flow(args).sync_universe(companies, at=args.at))


def _research_next(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    del stdin
    tasks = _flow(args).dispatch_tasks(
        limit=args.limit,
        at=args.at,
        from_end=args.from_end,
        trigger_kind=args.trigger_kind,
    )
    return {"count": len(tasks), "tasks": tasks}


def _research_enqueue_period(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    period = _report_period(args.period)
    if args.research_market != "cn-a" and not args.disclosures:
        raise ResearchFlowError(
            "港美股排期须提供 --disclosures；可使用 enqueue-latest 预览最新已披露周期"
        )
    if args.disclosures:
        return _schedule_disclosures(
            args, args.disclosures, apply=True, period=period, stdin=stdin
        )
    pool = _quality_pool(args).freeze_selection(args.selection_period or period)
    companies = [c for c in pool.companies if args.tier is None or c.tier == args.tier]
    flow = _flow(args)
    flow.register_universe(
        [CompanyRef(symbol=company.symbol, name=company.name) for company in companies],
        at=args.at,
    )
    update = flow.enqueue_research(
        [
            ResearchRequest(
                symbol=company.symbol,
                name=company.name,
                reason=f"完成 {period} 财报周期完整研究",
            )
            for company in companies
        ],
        report_period=period,
        trigger_kind=PERIODIC_TRIGGER,
        at=args.at,
    )
    return {
        "total": update.total,
        "enqueued": update.enqueued_tasks,
        "deduplicated": update.deduplicated,
    }


def _schedule_disclosures(args, source, *, apply=False, period=None, stdin=None):
    from .research_assets.research_flow import _financial_basis, _timestamp

    payload, _ = _load(source, stdin or sys.stdin)
    records = _records(payload, "disclosures")
    now = _timestamp(args.at)
    at = datetime.fromisoformat(now)
    previous_quarter = (at.month - 1) // 3
    year = at.year if previous_quarter else at.year - 1
    label = ("FY", "Q1", "H1", "Q3")[previous_quarter]
    selection_period = args.selection_period or period or f"{year}-{label}"
    store = _quality_pool(args)
    pool = store.preview_selection(selection_period)
    members = {c.symbol: c for c in pool.companies}
    tier = getattr(args, "tier", None)
    selected = {
        symbol for symbol, company in members.items() if tier is None or company.tier == tier
    }
    latest = {}
    for record in records:
        symbol = record["symbol"]
        if symbol not in members:
            raise ResearchFlowError(f"披露不属于目标市场质量池: {symbol}")
        if symbol not in selected:
            continue
        basis = _financial_basis(record["financial_basis"], cutoff=now)
        if basis is None:
            raise ResearchFlowError("披露依据不能为空")
        slot = _report_period(record["report_period"])
        if period and slot != period:
            continue
        item = {
            "symbol": symbol,
            "name": members[symbol].name,
            "report_period": slot,
            "financial_basis": basis,
        }
        if (
            symbol not in latest
            or basis["period_end"] > latest[symbol]["financial_basis"]["period_end"]
        ):
            latest[symbol] = item
        elif (
            basis["period_end"] == latest[symbol]["financial_basis"]["period_end"]
            and item != latest[symbol]
        ):
            raise ResearchFlowError(f"相同期末存在冲突披露，请明确使用版本: {symbol}")
    plan = sorted(latest.values(), key=lambda item: item["symbol"])
    result = {
        "market": args.research_market,
        "selection_period": pool.period,
        "plan": plan,
        "missing_disclosures": sorted(selected - latest.keys()),
        "applied": apply,
    }
    if apply:
        store.freeze_selection(selection_period, expected=pool)
        flow = _flow(args)
        # Existing slots and active tasks are explicit skips.
        tasks = flow._tasks()
        planned = []
        skipped = []
        for item in plan:
            path = flow._report_path(item["symbol"], item["report_period"])
            if path.exists() or any(t.symbol == item["symbol"] for t in tasks):
                skipped.append(item["symbol"])
            else:
                planned.append(item)
        flow.register_universe([CompanyRef(c.symbol, c.name) for c in pool.companies], at=now)
        enqueued = []
        for item in planned:
            update = flow.enqueue_research(
                [
                    ResearchRequest(
                        item["symbol"],
                        "按最新已披露财报完成完整研究",
                        item["name"],
                        item["financial_basis"],
                    )
                ],
                report_period=item["report_period"],
                trigger_kind=PERIODIC_TRIGGER,
                at=now,
            )
            enqueued.extend(update.enqueued_tasks)
        result.update(enqueued=enqueued, skipped=skipped)
    return result


def _research_enqueue_latest(args, stdin):
    return _schedule_disclosures(args, args.input, apply=args.apply, stdin=stdin)


def _research_enqueue_company(args, stdin):
    payload, _ = _load(args.input, stdin)
    requests = [
        ResearchRequest(
            item["symbol"], item.get("reason") or "用户指定的独立个股研究",
            item.get("name"), item.get("financial_basis"),
        )
        for item in _records(payload, "companies")
    ]
    update = _flow(args).enqueue_research(
        requests, report_period=args.period, trigger_kind=PERIODIC_TRIGGER, at=args.at,
    )
    return {
        "total": update.total,
        "enqueued": update.enqueued_tasks,
        "deduplicated": update.deduplicated,
    }


def _research_enqueue_rewrite(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    payload, _ = _load(args.input, stdin)
    metadata = payload if isinstance(payload, dict) else {}
    common_reason = metadata.get("reason")
    requests = []
    for item in _records(payload, "companies"):
        reason = item.get("reason") or common_reason
        if not reason:
            raise ValueError(f"{item.get('symbol', '<unknown>')} 缺少人工重写原因")
        requests.append(
            ResearchRequest(
                symbol=item["symbol"],
                name=item.get("name"),
                reason=reason,
            )
        )
    update = _flow(args).enqueue_research(
        requests,
        report_period=args.period,
        trigger_kind=MANUAL_REWRITE_TRIGGER,
        batch_id=args.batch_id,
        at=args.at or metadata.get("at"),
    )
    return {
        "total": update.total,
        "enqueued": update.enqueued_tasks,
        "deduplicated": update.deduplicated,
    }


def _research_requeue(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    del stdin
    return {"task": _flow(args).requeue_task(args.task_id)}


def _research_start(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    del stdin
    return {"task": _flow(args).start_task(args.task_id, at=args.at)}


def _research_complete(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    payload, _ = _load(args.input, stdin)
    if not isinstance(payload, dict):
        raise ValueError("研究结果必须是 JSON 对象")
    _reject_retired_dynamic_return_fields(payload)
    result_payload = payload.get("result", payload)
    if not isinstance(result_payload, dict):
        raise ValueError("result 必须是对象")
    task_id = args.task_id or payload.get("task_id")
    if not task_id:
        raise ValueError("研究结果必须绑定 research next 返回的 task_id")
    lease_id = args.lease_id or payload.get("lease_id")
    expected_spec = args.expected_spec_revision or payload.get("expected_spec_revision")
    state = _flow(args).apply_result(
        _research_result(result_payload),
        task_id=task_id,
        lease_id=lease_id,
        require_lease=bool(args.require_lease or lease_id),
        expected_spec_revision=expected_spec,
        at=args.at or payload.get("at"),
    )
    return {
        "symbol": state["symbol"],
        "status": state["status"],
        "value_range": state["value_range"],
        "return_model": state["return_model"],
        "return_model_note": state["return_model_note"],
        "report_period": state["report_period"],
        "basis_report_path": state["basis_report_path"],
        "standard_id": state["standard_id"],
        "spec_revision": state["spec_revision"],
        "accepted_at": state["accepted_at"],
        **({"decision_profile": state["decision_profile"]} if "decision_profile" in state else {}),
        **({"scenarios": state["scenarios"]} if "scenarios" in state else {}),
        **(
            {"capital_return_profile": state["capital_return_profile"]}
            if "capital_return_profile" in state
            else {}
        ),
    }


def _research_preflight(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    del stdin
    from .delivery.preflight import run_preflight

    report = run_preflight(
        Path(args.root),
        Path(args.work_dir),
        market=args.research_market,
        task_id=args.task_id,
        lease_id=args.lease_id,
        at=args.at,
        pack=args.pack,
        strict_urls=args.strict_urls,
        recompute=not args.no_recompute,
        refresh_model=args.refresh_model,
    )
    if not report["ok"]:
        raise ResearchFlowError("preflight failed: " + " | ".join(report["errors"]))
    return report


def _research_compile(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    del stdin
    from .delivery.compiler import compile_report

    wdir = Path(args.work_dir)
    meta = json.loads((wdir / "meta.json").read_text(encoding="utf-8"))
    narrative = (wdir / "narrative.md").read_text(encoding="utf-8")
    period = meta["report_period"]
    out_file = wdir / f"{period}-output.json"
    model_out = json.loads(out_file.read_text(encoding="utf-8")) if out_file.is_file() else None
    dossier = (
        json.loads((wdir / "dossier-facts.json").read_text(encoding="utf-8"))
        if (wdir / "dossier-facts.json").is_file()
        else None
    )
    compiled = compile_report(
        narrative,
        meta,
        model_out,
        dossier=dossier,
        has_model_files=(wdir / f"{period}.py").is_file(),
    )
    out_md = wdir / "report.md"
    out_md.write_text(compiled, encoding="utf-8")
    return {"ok": True, "report_path": str(out_md), "bytes": len(compiled.encode("utf-8"))}


def _research_complete_batch(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    payload, _ = _load(args.input, stdin)
    records = _records(payload, "items") if isinstance(payload, dict) else _records(payload, "items")
    items: list[tuple[ResearchResult, str, str | None, str | None]] = []
    for entry in records:
        _reject_retired_dynamic_return_fields(entry)
        res_payload = entry.get("result", entry)
        task_id = entry.get("task_id")
        if not task_id:
            raise ValueError("批量提交中每个条目均须包含 task_id")
        items.append(
            (
                _research_result(res_payload),
                task_id,
                entry.get("lease_id"),
                entry.get("expected_spec_revision"),
            )
        )
    batch_at = args.at or (payload.get("at") if isinstance(payload, dict) else None)
    batch_spec = args.expected_spec_revision or (
        payload.get("expected_spec_revision") if isinstance(payload, dict) else None
    )
    states = _flow(args).apply_results_batch(
        items, at=batch_at, expected_spec_revision=batch_spec
    )
    return {
        "ok": True,
        "committed": len(states),
        "symbols": [s["symbol"] for s in states],
    }


def _vault_stats(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    del stdin
    from .data.vault import ResearchVault

    return ResearchVault(Path(args.root) / args.vault_dir).stats()


def _vault_query(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    del stdin
    from .data.vault import ResearchVault

    vault = ResearchVault(Path(args.root) / args.vault_dir)
    keywords = [k.strip() for k in args.keywords.split(",") if k.strip()] if args.keywords else None
    pages = [int(p.strip()) for p in args.pages.split(",") if p.strip()] if args.pages else None
    return vault.query_pages(
        args.symbol,
        cutoff=args.cutoff,
        doc_type=args.doc_type,
        section=args.section,
        keywords=keywords,
        pages=pages,
        include_neighbors=not args.no_neighbors,
        max_chars=args.max_chars,
    )


def _data_sync(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    del stdin
    from .data.fetchers import sync_symbol_to_vault
    from .data.vault import ResearchVault

    vault = ResearchVault(Path(args.root) / args.vault_dir)
    return sync_symbol_to_vault(
        vault,
        args.symbol,
        start_date=args.start_date,
        cutoff=args.cutoff,
        download_periodic=not args.no_pdfs,
    )


def _data_ingest_local(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    del stdin
    from .data.vault import ResearchVault

    vault = ResearchVault(Path(args.root) / args.vault_dir)
    market = "hk" if args.symbol.startswith("HK:") else "cn-a"
    items = vault.ingest_local_directory(
        args.symbol,
        Path(args.dir),
        default_published_at=args.published_at,
        market=market,
    )
    return {"symbol": args.symbol, "ingested": len(items), "items": items}


def _data_dossier(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    del stdin
    from .data.dossier import build_facts_dossier, build_prior_review_pack
    from .data.vault import ResearchVault

    root = Path(args.root)
    vault = ResearchVault(root / args.vault_dir)
    out_dir = Path(args.out_dir)
    facts = build_facts_dossier(root, vault, args.symbol, args.period, cutoff=args.cutoff, out_dir=out_dir)
    prior = build_prior_review_pack(
        root, args.symbol, out_dir, current_period=args.period, cutoff=args.cutoff
    )
    return {**facts, "has_prior_review": prior is not None}


def _data_sector_pack(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    del stdin
    from .data.dossier import build_sector_pack

    return build_sector_pack(Path(args.root), args.topic, cutoff=args.cutoff, out_dir=Path(args.out_dir))


def _data_triage(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    del stdin
    from .data.screener import screen_triage

    return screen_triage(Path(args.root), market=args.market, period=args.period)


def _batch_prepare(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    del stdin
    from .orchestrator import prepare_batch

    root = Path(args.root)
    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()] if args.symbols else None
    return prepare_batch(
        root,
        market=args.market,
        period=args.period,
        cutoff=args.cutoff,
        work_root=Path(args.work_root),
        vault_dir=root / args.vault_dir,
        symbols=symbols,
        from_queue=args.from_queue,
        fetch_online=args.fetch_online,
        fetch_liquidity=args.fetch_liquidity,
        local_source_root=Path(args.local_source_root) if args.local_source_root else None,
        workers=args.workers,
    )


def _batch_verify(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    del stdin
    from .orchestrator import verify_batch

    rep = verify_batch(
        Path(args.root),
        work_root=Path(args.work_root),
        market=args.market,
        workers=args.workers,
        pack=not args.no_pack,
        strict_urls=args.strict_urls,
    )
    if not rep["ok"]:
        raise ResearchFlowError(f"batch verify failed for {rep['failed']} companies; see {rep['summary_path']}")
    return rep


def main(
    argv: Sequence[str] | None = None,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    input_stream = stdin or sys.stdin
    output_stream = stdout or sys.stdout
    error_stream = stderr or sys.stderr
    args = build_parser().parse_args(argv)
    try:
        result = args.handler(args, input_stream)
    except (
        ResearchFlowError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
    ) as exc:
        _emit({"ok": False, "error": str(exc)}, error_stream)
        return 1
    _emit(result, output_stream)
    return 0


__all__ = ["build_parser", "main"]
