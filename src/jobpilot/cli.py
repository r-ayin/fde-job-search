"""JobPilot 统一 CLI（全国、全行业全岗位通用）。

子命令：
  jobpilot init --city 成都 --role 产品经理 --auto --verify  # 一键建档 + Agent 模型自动匹配 + 双能力实测
  jobpilot doctor --save                                     # 实测文本分析 + 视觉多模态双能力
  jobpilot cities [关键字]                                   # 查询全国 65+ 城市及平台城市码
  jobpilot import <jobs.json|jsonl>                          # 导入任意来源岗位并自动归一化 Schema
  jobpilot collect --source beisen|mokahr|boss               # 按配置城市/关键词多源采集
  jobpilot score [--no-llm] [--min-score 60]                 # 两阶段通用匹配评分（规则 + LLM）
  jobpilot draft [--min-score 65] [--no-llm]                 # 为高分岗位生成差异化打招呼草稿
  jobpilot approve [--min-score 65]                          # 人工审阅确认待发送草稿
  jobpilot send [--execute] [--limit 5]                      # 默认 dry-run 预演，加 --execute 才实发
  jobpilot parse-image <poster.png>                          # 用视觉多模态模型解析图片型 JD 并入库
  jobpilot export --out jobs.csv                             # 导出评分与匹配理由 CSV
  jobpilot status                                            # 查看岗位漏斗统计与模型就绪状态
  jobpilot relay [--port 18793]                              # 启动安全加固版 CDP Relay
"""

import argparse
import json
import sys
from pathlib import Path

from . import china_cities, config
from .browser.pacing import Pacing, RiskCircuitBreaker
from .browser.relay import DEFAULT_PORT, run_relay
from .llm import matcher, resolver, writer
from .models import CandidateProfile, normalize_job
from .outreach.sender import SafeSender
from .storage.store import JobStore


def _print_model_report(report: dict) -> None:
    print(f"宿主 Agent 环境: {report['agent']}")
    print(f"发现候选: 文本分析 {report['analysis_candidates_count']} 个 | 视觉多模态 {report['vision_candidates_count']} 个")
    a, ap = report.get("selected_analysis"), report.get("analysis_probe")
    if a:
        st = "PASS" if (ap and ap.get("ok")) else ("DETECTED(未实测)" if ap is None else "FAIL")
        ms = f" {ap['latency_ms']}ms" if ap and ap.get("latency_ms") else ""
        print(f"  [分析模型] {st:<16} {a['name']} / {a['model']} ({a['protocol']}){ms}")
    else:
        reason = (ap or {}).get("error") or "未发现可用凭据，评分将自动降级为内置通用规则引擎"
        print(f"  [分析模型] FALLBACK(规则)   {reason}")

    v, vp = report.get("selected_vision"), report.get("vision_probe")
    if v:
        st = "PASS" if (vp and vp.get("ok")) else ("DETECTED(未实测)" if vp is None else "FAIL")
        ms = f" {vp['latency_ms']}ms" if vp and vp.get("latency_ms") else ""
        print(f"  [视觉模型] {st:<16} {v['name']} / {v['model']} ({v['protocol']}){ms}")
    else:
        reason = (vp or {}).get("error") or "未发现视觉多模态模型（图片 JD 解析与视觉风控哨兵需配置多模态模型）"
        print(f"  [视觉模型] MISSING          {reason}")

    if not a and not v:
        print("\n提示：配置以下任意环境变量后重新执行 `jobpilot init --auto --verify` 即可自动匹配：")
        print("  GEMINI_API_KEY / ANTHROPIC_API_KEY / OPENAI_API_KEY / DASHSCOPE_API_KEY / DEEPSEEK_API_KEY / 本地 Ollama")


def cmd_init(args) -> int:
    config.ensure_workspace()
    profile = config.load_profile()

    cities_in = args.city or []
    roles_in = args.role or []
    skills_in = args.skill or []
    if not cities_in and not args.auto and not args.non_interactive and sys.stdin.isatty():
        raw = input("目标城市（空格分隔，留空默认 全国）: ").strip()
        cities_in = raw.split() if raw else ["全国"]
    if not roles_in and not args.auto and not args.non_interactive and sys.stdin.isatty():
        raw = input("目标岗位方向（空格分隔，如 后端工程师 产品经理 临床运营）: ").strip()
        roles_in = raw.split() if raw else []

    if cities_in:
        profile.target_cities = [china_cities.resolve_city(c)["short_name"] for c in cities_in]
    if roles_in:
        profile.target_roles = roles_in
    if skills_in:
        profile.skills = skills_in
    if args.min_salary is not None:
        profile.salary_min_k = float(args.min_salary)
    if args.target_salary is not None:
        profile.salary_target_k = float(args.target_salary)

    if (cities_in or roles_in or skills_in or args.min_salary is not None
            or args.target_salary is not None or not config.PROFILE_PATH.is_file()):
        saved_p = config.save_profile(profile)
        print(f"求职画像已写入: {saved_p}")

    if not config.COMPANIES_PATH.is_file():
        ex = config.EXAMPLES_DIR / "companies.example.json"
        if ex.is_file():
            config.COMPANIES_PATH.write_text(ex.read_text(encoding="utf-8"), encoding="utf-8")
            print(f"企业官网池模板已初始化: {config.COMPANIES_PATH}")

    JobStore(config.DB_PATH)  # 初始化 SQLite
    report = resolver.auto_match_and_verify(
        include_local_probe=not args.no_local_probe,
        verify_live=args.verify,
        save=True,
    )
    _print_model_report(report)
    if args.json:
        print(json.dumps({
            "profile": profile.to_dict(),
            "model_report": {k: v for k, v in report.items() if k not in ("selected_analysis", "selected_vision")},
        }, ensure_ascii=False, indent=2))
    if args.strict and not (report["ready_for_analysis"] and report["ready_for_vision"]):
        return 2
    return 0


def cmd_doctor(args) -> int:
    print("=== 1. 求职工作区与画像检查 ===")
    prof = config.load_profile()
    print(f"  工作区: {config.WORKSPACE_DIR}")
    print(f"  目标城市: {', '.join(prof.target_cities) or '全国'} | 远程: {prof.allow_remote}")
    print(f"  目标岗位: {', '.join(prof.target_roles) or '(未限定，全岗位通用)'}")
    st = JobStore(config.DB_PATH).stats()
    print(f"  岗位库: 共 {st['total']} 条 | 状态分布: {st['by_status']}")

    print("\n=== 2. Agent 模型自动匹配与双能力实测 ===")
    report = resolver.auto_match_and_verify(
        include_local_probe=not args.no_local_probe,
        verify_live=not args.no_verify,
        save=args.save,
    )
    _print_model_report(report)
    if args.strict:
        return 0 if (report["ready_for_analysis"] and report["ready_for_vision"]) else 2
    return 0 if (report["ready_for_analysis"] or report["ready_for_vision"] or args.no_verify) else 1


def cmd_cities(args) -> int:
    rows = china_cities.list_cities(args.keyword or "")
    print(f"共匹配 {len(rows)} 个城市：")
    for c in rows:
        print(f"  {c['name']:<8} {c['province']:<6} boss_code={c['boss_code']}")
    return 0


def _load_json_or_jsonl(path_str: str):
    raw = sys.stdin.read() if path_str == "-" else Path(path_str).read_text(encoding="utf-8")
    text = raw.strip()
    if not text:
        return []
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data.get("jobs") if isinstance(data.get("jobs"), list) else [data]
        if isinstance(data, list):
            return data
    except json.JSONDecodeError:
        pass
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def cmd_import(args) -> int:
    items = _load_json_or_jsonl(args.file)
    store = JobStore(config.DB_PATH)
    n = store.upsert_many(items)
    print(f"已归一化入库 {n} 条岗位 → {config.DB_PATH}")
    return 0


def cmd_collect(args) -> int:
    profile = config.load_profile()
    companies = config.load_companies()
    cities = args.city or profile.target_cities
    keywords = args.keyword or (profile.target_roles + profile.role_synonyms)
    store = JobStore(config.DB_PATH)
    collected = []

    if args.source in ("beisen", "all"):
        from .collectors.beisen import collect_beisen_companies
        beisen_jobs = collect_beisen_companies(
            companies.get("beisen") or [],
            target_cities=cities,
            title_keywords=keywords,
            exclude_keywords=profile.exclude_title_keywords,
            allow_remote=profile.allow_remote,
            category=args.category,
            debug=args.debug,
        )
        collected.extend(beisen_jobs)

    if args.source in ("mokahr", "all"):
        from .collectors.mokahr import collect_moka_companies
        moka_jobs = collect_moka_companies(
            companies.get("mokahr") or [],
            target_cities=cities,
            title_keywords=keywords,
            exclude_keywords=profile.exclude_title_keywords,
            allow_remote=profile.allow_remote,
            jd_limit=args.limit,
        )
        collected.extend(moka_jobs)

    if args.source == "boss":
        from .browser.cdp import RelayCDP
        from .collectors.boss_cdp import fetch_details_paced, search_jobs_via_cdp
        cdp = RelayCDP(port=args.relay_port, session=args.session)
        boss_jobs = []
        for city in (cities or ["全国"]):
            for kw in (keywords or [""]):
                if not kw:
                    continue
                boss_jobs.extend(search_jobs_via_cdp(cdp, kw, city=city))
        if boss_jobs and not args.no_details:
            fetch_details_paced(cdp, boss_jobs, limit=min(args.limit, 10))
        collected.extend(boss_jobs)

    saved = store.upsert_many(collected)
    print(f"采集完成：入库 {saved} 条岗位（目标城市: {cities}）")
    return 0


def cmd_score(args) -> int:
    profile = config.load_profile()
    store = JobStore(config.DB_PATH)
    jobs = store.list_jobs(status=args.status or "", limit=args.limit)
    if not args.status:
        jobs = [j for j in jobs if j.status not in ("sent", "skipped")]
    if not jobs:
        print("没有待评分岗位。请先运行 `jobpilot import config/examples/jobs_sample.json` 或 `jobpilot collect`。")
        return 0
    scored = []
    for job in jobs:
        rep = matcher.score_job(job, profile, use_llm=not args.no_llm)
        store.update_match(job.uid, rep["score"], rep["grade"], rep, status="scored")
        scored.append((job, rep))
    scored.sort(key=lambda x: -x[1]["score"])
    print(f"{'等级':<4} {'分':>3}  {'公司':<16} {'岗位':<24} {'薪资':<12} {'引擎':<14} 结论")
    print("-" * 105)
    for job, rep in scored:
        if rep["score"] < args.min_score:
            continue
        print(
            f"{rep['grade']:<4} {rep['score']:>3}  {job.company[:14]:<16} {job.title[:22]:<24} "
            f"{(job.salary or '-')[:10]:<12} {rep['engine'][:12]:<14} {rep['summary'][:40]}"
        )
    return 0


def cmd_draft(args) -> int:
    profile = config.load_profile()
    store = JobStore(config.DB_PATH)
    jobs = [j for j in store.list_jobs(min_score=args.min_score, limit=args.limit * 2)
            if j.status in ("collected", "scored")][:args.limit]
    if not jobs:
        print(f"没有待生成草稿且评分 ≥ {args.min_score} 的岗位（已批准/已投递岗位不会重复生成）。")
        return 0
    for job in jobs:
        msg, engine, errs = writer.generate_draft(job, profile, use_llm=not args.no_llm)
        store.update_draft(job.uid, msg, status="drafted")
        warn = f" ⚠️ 门禁提醒: {'; '.join(errs)}" if errs else " ✓ 门禁通过"
        print(f"[{job.match_grade}/{job.match_score}] {job.company} · {job.title} ({engine}){warn}")
        print(msg)
        print("-" * 60)
    return 0


def cmd_approve(args) -> int:
    store = JobStore(config.DB_PATH)
    jobs = store.list_jobs(status="drafted", min_score=args.min_score, limit=args.limit)
    approved = 0
    for job in jobs:
        errs = config.validate_outreach_message(job.draft_message)
        if errs:
            print(f"跳过 {job.uid}（文案未过门禁: {'; '.join(errs)}）")
            continue
        store.update_status(job.uid, "approved")
        approved += 1
    print(f"已批准 {approved} 条草稿进入待发送队列。")
    return 0


def cmd_send(args) -> int:
    dry_run = not args.execute
    profile = config.load_profile()
    store = JobStore(config.DB_PATH)
    pacing = Pacing(batch_cap=args.limit)
    if args.reset_trip:
        pacing.reset_trip()
        print("已重置熔断状态。")

    status_filter = "approved" if not dry_run else ""
    jobs = [j for j in store.list_jobs(status=status_filter, min_score=args.min_score, limit=args.limit * 3) if j.draft_message]
    if not jobs:
        print("没有带草稿的待发送岗位。请先运行 `jobpilot draft` 与 `jobpilot approve`。")
        return 0

    allow = pacing.check_before_round(min(args.limit, len(jobs)))
    todo = jobs[:allow]

    cdp = None
    if not dry_run:
        from .browser.cdp import RelayCDP
        cdp = RelayCDP(port=args.relay_port, session=args.session)

    sender = SafeSender(cdp, dry_run=dry_run, skip_open=args.skip_open, use_vision_guard=args.vision_guard)
    print(f"模式: {'DRY-RUN 预演（默认安全模式）' if dry_run else '⚠️ 实发模式'} | 本轮 {len(todo)} 条")
    ok_cnt = 0
    for idx, job in enumerate(todo):
        try:
            ok, note = sender.send_job(job, job.draft_message, profile=profile)
        except RiskCircuitBreaker as e:
            pacing.trip(e)
            print(f"⛔ 熔断停止: {e}")
            break
        print(f"[{idx + 1}/{len(todo)}] {'OK  ' if ok else 'FAIL'} {job.company} · {job.title} | {note}")
        if ok:
            ok_cnt += 1
            if not dry_run:
                pacing.record_success()
                store.update_status(job.uid, "sent")
        if not dry_run and idx < len(todo) - 1:
            pacing.wait_between(idx, len(todo))
    print(f"完成：{ok_cnt}/{len(todo)}")
    return 0


def cmd_parse_image(args) -> int:
    from .vision.analyzer import parse_jd_image
    raw = parse_jd_image(args.image)
    job = normalize_job({**raw, "source": "image_jd"})
    store = JobStore(config.DB_PATH)
    store.upsert_many([job])
    print(json.dumps(job.to_dict(), ensure_ascii=False, indent=2))
    print(f"已解析并入库: {job.uid}")
    return 0


def cmd_export(args) -> int:
    store = JobStore(config.DB_PATH)
    jobs = store.list_jobs(min_score=args.min_score, limit=2000)
    out = Path(args.out)
    out.write_bytes(store.export_csv(jobs))
    print(f"已导出 {len(jobs)} 条岗位 → {out}")
    return 0


def cmd_status(args) -> int:
    prof = config.load_profile()
    st = JobStore(config.DB_PATH).stats()
    saved = resolver._read_json_safe(config.MODEL_CONFIG_PATH)
    print(f"目标城市: {', '.join(prof.target_cities) or '全国'} | 目标岗位: {', '.join(prof.target_roles) or '全岗位'}")
    print(f"岗位库: 共 {st['total']} 条 | 状态: {st['by_status']} | 来源: {st['by_source']}")
    print(f"宿主 Agent: {saved.get('agent') or resolver.detect_host_agent()}")
    print(f"  分析模型: {(saved.get('analysis') or {}).get('model') or '规则兜底'} (verified={bool(saved.get('analysis_verified'))})")
    print(f"  视觉模型: {(saved.get('vision') or {}).get('model') or '未配置'} (verified={bool(saved.get('vision_verified'))})")
    return 0


def cmd_relay(args) -> int:
    run_relay(port=args.port, gateway_token=args.token or "")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="jobpilot", description="全国全行业通用求职自动化与 AI 匹配工具集")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="一键初始化求职画像 + 自动匹配 Agent 模型 + 双能力实测")
    p_init.add_argument("--city", nargs="*", help="目标城市（支持多城或 全国）")
    p_init.add_argument("--role", nargs="*", help="目标岗位方向（如 产品经理 后端工程师 临床运营）")
    p_init.add_argument("--skill", nargs="*", help="核心技能关键词")
    p_init.add_argument("--min-salary", type=float, default=None, help="最低期望月薪（K）")
    p_init.add_argument("--target-salary", type=float, default=None, help="目标期望月薪（K）")
    p_init.add_argument("--auto", action="store_true", help="非交互自动匹配宿主 Agent 模型")
    p_init.add_argument("--non-interactive", action="store_true")
    p_init.add_argument("--verify", action="store_true", default=True)
    p_init.add_argument("--no-verify", dest="verify", action="store_false")
    p_init.add_argument("--no-local-probe", action="store_true")
    p_init.add_argument("--strict", action="store_true")
    p_init.add_argument("--json", action="store_true")

    p_doc = sub.add_parser("doctor", help="自动匹配模型并实测分析+视觉双能力")
    p_doc.add_argument("--no-verify", action="store_true")
    p_doc.add_argument("--save", action="store_true")
    p_doc.add_argument("--no-local-probe", action="store_true")
    p_doc.add_argument("--strict", action="store_true")

    p_c = sub.add_parser("cities", help="查看/搜索全国城市及平台城市码")
    p_c.add_argument("keyword", nargs="?", default="")

    p_imp = sub.add_parser("import", help="导入 JSON/JSONL 岗位并归一化入库")
    p_imp.add_argument("file")

    p_col = sub.add_parser("collect", help="按配置城市与关键词多源采集")
    p_col.add_argument("--source", choices=["beisen", "mokahr", "boss", "all"], default="beisen")
    p_col.add_argument("--city", nargs="*")
    p_col.add_argument("--keyword", nargs="*")
    p_col.add_argument("--category", default="1", help="北森招聘类型：1=社招 2=校招 3=实习 空=全部")
    p_col.add_argument("--limit", type=int, default=30)
    p_col.add_argument("--no-details", action="store_true", help="BOSS 采集时跳过详情页 JD 抓取")
    p_col.add_argument("--relay-port", type=int, default=DEFAULT_PORT)
    p_col.add_argument("--session", default="")
    p_col.add_argument("--debug", action="store_true")

    p_sc = sub.add_parser("score", help="对岗位库执行通用两阶段匹配评分")
    p_sc.add_argument("--status", default="")
    p_sc.add_argument("--min-score", type=float, default=0)
    p_sc.add_argument("--limit", type=int, default=200)
    p_sc.add_argument("--no-llm", action="store_true")

    p_dr = sub.add_parser("draft", help="为高分岗位生成差异化打招呼草稿")
    p_dr.add_argument("--min-score", type=float, default=60)
    p_dr.add_argument("--limit", type=int, default=20)
    p_dr.add_argument("--no-llm", action="store_true")

    p_ap = sub.add_parser("approve", help="审核批准草稿进入待发送队列")
    p_ap.add_argument("--min-score", type=float, default=60)
    p_ap.add_argument("--limit", type=int, default=20)

    p_sd = sub.add_parser("send", help="安全节奏投递（默认 dry-run，实发需显式 --execute）")
    p_sd.add_argument("--execute", action="store_true", help="显式开启真实发送（不加此参数默认仅 dry-run 预演）")
    p_sd.add_argument("--limit", type=int, default=5)
    p_sd.add_argument("--min-score", type=float, default=60)
    p_sd.add_argument("--skip-open", action="store_true")
    p_sd.add_argument("--vision-guard", action="store_true", help="发送前调用视觉模型检测页面是否存在验证码/弹窗")
    p_sd.add_argument("--reset-trip", action="store_true", help="人工确认账号安全后重置熔断")
    p_sd.add_argument("--relay-port", type=int, default=DEFAULT_PORT)
    p_sd.add_argument("--session", default="")

    p_pi = sub.add_parser("parse-image", help="使用视觉多模态模型解析招聘海报/截图 JD 并入库")
    p_pi.add_argument("image")

    p_ex = sub.add_parser("export", help="导出带匹配得分与依据的 CSV")
    p_ex.add_argument("--out", default="jobs_export.csv")
    p_ex.add_argument("--min-score", type=float, default=0)

    sub.add_parser("status", help="查看岗位漏斗与模型能力状态")

    p_rl = sub.add_parser("relay", help="启动安全加固版本地 CDP Relay")
    p_rl.add_argument("--port", type=int, default=DEFAULT_PORT)
    p_rl.add_argument("--token", default="")
    return ap


def main(argv=None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    handlers = {
        "init": cmd_init, "doctor": cmd_doctor, "cities": cmd_cities,
        "import": cmd_import, "collect": cmd_collect, "score": cmd_score,
        "draft": cmd_draft, "approve": cmd_approve, "send": cmd_send,
        "parse-image": cmd_parse_image, "export": cmd_export,
        "status": cmd_status, "relay": cmd_relay,
    }
    return handlers[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main() or 0)
