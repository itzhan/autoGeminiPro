from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any, List, Tuple

BASE_DIR = Path(__file__).resolve().parent
TOOLS_DIR = BASE_DIR / "tools"
if TOOLS_DIR.exists():
    sys.path.insert(0, str(TOOLS_DIR))

from auto_browser import apply_student_offer_get_url, attach_by_port, window_name_from_email
from auto_io import (
    append_url_lines,
    append_email_url_rows,
    append_usage_records,
    mark_gmail_ineligible_and_persist,
    mark_gmail_used,
    read_gmail_rows,
    reserve_cards,
    rewrite_url_file,
    write_lines,
    write_gmail_rows,
    increment_card_used_and_bind_email,
)
from auto_paths import CARDS_FILE, migrate_legacy_data_files
from auto_runner import run_in_threads, run_phase1, run_phase2
from auto_step import set_step_mode, step_pause
from auto_types import GmailAccount, Job
from auto_verify import verify_sheerid_urls
from sync_ip_and_open_browser import (
    decrement_use_count_by_proxy_raw,
    load_env_file,
    prepare_ip_and_open_browser,
    roxy_close,
    roxy_close_and_delete,
)


def build_gmail_pool(rows: List[List[str]]) -> List[Tuple[GmailAccount, int]]:
    pool: List[Tuple[GmailAccount, int]] = []
    for idx, parts in enumerate(rows):
        if len(parts) < 3:
            continue
        used_flag = parts[3] if len(parts) >= 4 else ""
        eligible_flag = parts[4] if len(parts) >= 5 else ""
        if used_flag == "1" or eligible_flag == "0":
            continue
        pool.append((GmailAccount(email=parts[0], password=parts[1], totp_secret=parts[2]), idx))
    return pool


def main() -> None:
    load_env_file()
    migrate_legacy_data_files()

    max_attempts = int(os.environ.get("AUTO_RETRY_MAX", "3"))
    base_delay_s = float(os.environ.get("AUTO_RETRY_DELAY_S", "3"))
    backoff = float(os.environ.get("AUTO_RETRY_BACKOFF", "1.6"))
    api_key = os.environ.get("SHEERID_API_KEY", "")
    debug = os.environ.get("AUTO_DEBUG", "").strip() == "1"

    raw = input("本次并发数量（默认1）：").strip()
    concurrency = 1 if not raw else max(1, int(raw))

    # 单步模式：每个关键步骤都需要回车确认，便于调试
    step_env = os.environ.get("AUTO_STEP", "").strip()
    if step_env == "":
        step_choice = input("单步调试模式：输入1=开启（每步回车继续），其它=关闭：").strip()
        step_mode = (step_choice == "1")
    else:
        step_mode = (step_env == "1")
    set_step_mode(step_mode)
    if step_mode:
        print("已开启单步调试模式：脚本将在关键步骤暂停等待回车。")
        if concurrency != 1:
            print(f"单步模式下为避免多线程抢占 stdin，将并发强制改为 1（你输入的是 {concurrency}）")
            concurrency = 1

    # 运行时由用户选择是否自动验证（回车=自动；输入1=不自动）
    # 说明：自动验证会发起 batch.1key.me 请求，可能按次数计费；不自动则只保存 data/url.txt 供人工验证。
    auto_choice = input("学生资格验证：回车=自动批量验证（省次数/计费），输入1=不自动（只保存 data/url.txt）：").strip()
    auto_verify_enabled = (auto_choice == "")
    if auto_verify_enabled and not api_key:
        print("提示：你选择了自动验证，但未设置 SHEERID_API_KEY，将改为不自动（仅保存 URL 供人工处理）")
        auto_verify_enabled = False

    # 本次运行先清空 data/url.txt（保证按行存储且只包含本次抓到的 URL）
    rewrite_url_file([])

    # 1) 准备可用 Gmail 列表（本次运行会按需“跳过并标记无学生优惠 URL 的账号”，继续取下一个）
    gmail_rows = read_gmail_rows()
    gmail_pool = build_gmail_pool(gmail_rows)
    if len(gmail_pool) < concurrency:
        raise RuntimeError(f"data/gmail.csv 可用账号不足：需要 {concurrency} 个，实际 {len(gmail_pool)} 个")

    cards, card_indices, card_lines = reserve_cards(concurrency)

    # 2) 批量打开指纹浏览器（窗口名=邮箱前缀），拿到端口后再并发跑自动化
    opened_dir_ids: List[Any] = []
    jobs: List[Job] = []
    for i in range(concurrency):
        gmail, gmail_line_idx = gmail_pool.pop(0)
        card = cards[i]
        win_name = window_name_from_email(gmail.email)

        proxy_raw, port, dir_id, _open_data = prepare_ip_and_open_browser(interactive=True, window_name=win_name)
        print(f"[{i}] 已打开：port={port} dirId={dir_id} proxy_raw={proxy_raw}")
        opened_dir_ids.append(dir_id)
        step_pause(f"[{i}] 指纹浏览器已打开（port={port}）")

        jobs.append(
            Job(
                idx=i,
                proxy_raw=proxy_raw,
                port=int(port),
                dir_id=dir_id,
                gmail=gmail,
                gmail_line_idx=gmail_line_idx,
                card=card,
                card_line_idx=card_indices[i],
            )
        )

    # 3) Phase1：并发登录、获取 URL 并自动验证 SheerID，全部完成后统一写入 data/url.txt + data/email_url.csv
    while True:
        jobs = run_in_threads(
            jobs,
            lambda j: run_phase1(
                j,
                max_attempts=max_attempts,
                base_delay_s=base_delay_s,
                backoff=backoff,
                api_key=api_key,
                debug=debug,
            ),
            concurrency=concurrency,
            sequential=step_mode,
        )

        need_replace = [j for j in jobs if (not j.phase1_ok) and (j.phase1_no_offer_url or j.phase1_offer_not_available)]
        if not need_replace:
            break

        for j in need_replace:
            if j.phase1_offer_not_available:
                print(f"[{j.idx}] 提示无资格（This offer is not available），将标记无资格并回收窗口/次数：{j.gmail.email}")
                mark_gmail_ineligible_and_persist(gmail_rows, j.gmail_line_idx)
                # 回收窗口 + 回滚 IP use_count（因为该窗口会被删除且不再使用）
                old_dir_id = j.dir_id
                old_proxy_raw = j.proxy_raw
                try:
                    roxy_close_and_delete(old_dir_id)
                except Exception as e:  # noqa: BLE001
                    print(f"[{j.idx}] 删除窗口失败（忽略继续）：dirId={old_dir_id} err={e}")
                try:
                    decrement_use_count_by_proxy_raw(old_proxy_raw)
                except Exception as e:  # noqa: BLE001
                    print(f"[{j.idx}] 回滚 IP 次数失败（忽略继续）：proxy_raw={old_proxy_raw} err={e}")
                try:
                    if old_dir_id in opened_dir_ids:
                        opened_dir_ids.remove(old_dir_id)
                except Exception:
                    pass
            else:
                print(f"[{j.idx}] 未获取到学生优惠 URL，将标记该账号为无资格并切换下一个：{j.gmail.email}")
                mark_gmail_ineligible_and_persist(gmail_rows, j.gmail_line_idx)

            if not gmail_pool:
                print(f"[{j.idx}] 已无更多可用账号可切换，保留为 Phase1 失败")
                continue

            new_gmail, new_gmail_line_idx = gmail_pool.pop(0)
            win_name = window_name_from_email(new_gmail.email)
            proxy_raw, port, dir_id, _open_data = prepare_ip_and_open_browser(interactive=True, window_name=win_name)
            print(f"[{j.idx}] 已切换并打开：port={port} dirId={dir_id} proxy_raw={proxy_raw}")
            opened_dir_ids.append(dir_id)
            step_pause(f"[{j.idx}] 切换后指纹浏览器已打开（port={port}）")

            # 重置为新账号，继续跑 Phase1（卡不变）
            j.proxy_raw = proxy_raw
            j.port = int(port)
            j.dir_id = dir_id
            j.gmail = new_gmail
            j.gmail_line_idx = new_gmail_line_idx
            j.offer_url = ""
            j.phase1_ok = False
            j.phase1_no_offer_url = False
            j.phase1_offer_not_available = False
            j.sheerid_auto_verify_ok = False
            j.error_phase1 = ""
            j.error_sheerid_auto_verify = ""

    ok1 = [j for j in jobs if j.phase1_ok and (j.offer_url or j.offer_already_verified)]
    bad1 = [j for j in jobs if not j.phase1_ok]
    for j in bad1:
        print(f"[{j.idx}] Phase1 失败：{j.gmail.email} err={j.error_phase1}")

    # 统一整理并覆盖写一次：顺序稳定、去重，也能消除重试导致的潜在重复
    rewrite_url_file([j.offer_url for j in jobs if j.offer_url])
    append_email_url_rows([(j.gmail.email, j.offer_url) for j in jobs if j.offer_url])

    verify_warn = [j for j in ok1 if j.error_sheerid_auto_verify]
    for j in verify_warn:
        print(f"[{j.idx}] SheerID 自动验证失败（已跳过，改为人工完成）：{j.gmail.email} err={j.error_sheerid_auto_verify}")

    already_verified = [j for j in ok1 if j.offer_already_verified]
    if already_verified:
        print(f"提示：有 {len(already_verified)} 个账号已出现 Get student offer（视为已验证，无需 URL）")

    # 可选：逐个自动验证（每个账号单独提交）
    if auto_verify_enabled and api_key:
        to_verify = [j for j in ok1 if j.offer_url and not j.offer_already_verified]
        if to_verify:
            total = len(to_verify)
            print(f"本次将逐个自动验证 SheerID：{total} 个 URL（每个账号单独提交）")
            input("确认开始提交验证请求？按回车开始：")
            for j in to_verify:
                for attempt in range(1, 4):
                    try:
                        result_map, summary = verify_sheerid_urls([j.offer_url], api_key=api_key, debug=debug)
                        ok, err = result_map.get(j.offer_url, (False, "未返回该 URL 的结果"))
                        j.sheerid_auto_verify_ok = ok
                        j.error_sheerid_auto_verify = "" if ok else err
                        if ok:
                            try:
                                total_cost = summary.get("total_cost")
                                last_quota = summary.get("last_quota")
                                if total_cost is not None or last_quota is not None:
                                    print(f"[{j.idx}] 验证消耗：cost={total_cost} 剩余quota={last_quota}")
                            except Exception:
                                pass
                            break
                    except Exception as e:  # noqa: BLE001
                        j.sheerid_auto_verify_ok = False
                        j.error_sheerid_auto_verify = str(e)

                    # 失败则刷新页面重试（最多 3 次）
                    try:
                        _, tab = attach_by_port(int(j.port))
                        tab.refresh()
                        time.sleep(2)
                        url = apply_student_offer_get_url(tab)
                        j.offer_url = url.url
                        j.offer_already_verified = bool(url.already_verified)
                        if j.offer_already_verified:
                            j.sheerid_auto_verify_ok = True
                            j.error_sheerid_auto_verify = ""
                            break
                        if j.offer_url:
                            append_url_lines([j.offer_url])
                            append_email_url_rows([(j.gmail.email, j.offer_url)])
                        else:
                            j.error_sheerid_auto_verify = "刷新后未获取到 URL"
                    except Exception as e:  # noqa: BLE001
                        j.error_sheerid_auto_verify = f"刷新后获取 URL 失败：{e}"

                if not j.sheerid_auto_verify_ok:
                    print(f"[{j.idx}] SheerID 自动验证失败：{j.gmail.email} err={j.error_sheerid_auto_verify}")

    print(
        f"Phase1 完成：成功 {len(ok1)} 失败 {len(bad1)}（URL 已写入 data/url.txt；自动 API 验证{'已开启' if auto_verify_enabled else '已关闭'}）"
    )
    if ok1:
        if not auto_verify_enabled:
            input("如需验证请先手动打开 data/url.txt 里的链接完成验证；完成后按回车继续 Phase2（绑卡）：")
    else:
        print("Phase1 全部失败，退出流程")
        return

    # 4) Phase2：并发学生验证/绑卡（只跑 Phase1 成功的）
    ok1 = run_in_threads(
        ok1,
        lambda j: run_phase2(j, max_attempts=max_attempts, base_delay_s=base_delay_s, backoff=backoff),
        concurrency=concurrency,
        sequential=step_mode,
    )

    ready2 = [j for j in ok1 if j.phase2_ready_for_manual]
    bad2 = [j for j in ok1 if not j.phase2_ready_for_manual]
    for j in bad2:
        print(f"[{j.idx}] Phase2 未到达人工操作界面：{j.gmail.email} err={j.error_phase2}")

    if not ready2:
        print("Phase2 全部未到达人工操作界面，退出流程")
        return

    prep_failed = [j for j in ready2 if j.phase2_prepare_failed]
    for j in prep_failed:
        print(f"[{j.idx}] Phase2 自动准备失败（已转人工处理，仍会计为成功）：{j.gmail.email} err={j.error_phase2}")

    input(
        f"Phase2 已到达人工处理阶段：{len(ready2)}/{len(ok1)}。"
        "请人工完成 Save card / Subscribe 等操作，全部完成后按回车继续记录使用次数："
    )

    # 按用户回车作为“已人工完成”的确认：跳过 Save/Subscribe 的自动点击，直接视为成功
    for j in ready2:
        j.phase2_ok = True

    ok2 = ready2

    # 5) 统一落盘：只对 Phase2 成功的标记邮箱/卡片，并写 data/usage_record.csv
    for j in ok2:
        mark_gmail_used(gmail_rows, j.gmail_line_idx)
        increment_card_used_and_bind_email(card_lines, j.card_line_idx, j.gmail.email)

    write_gmail_rows(gmail_rows)
    write_lines(CARDS_FILE, card_lines)
    append_usage_records([(j.proxy_raw, j.gmail.email, j.card.number) for j in ok2])

    print(f"本次完成：成功 {len(ok2)} / {concurrency}")

    # 记录完成后自动关闭所有已打开窗口（可通过 AUTO_CLOSE_WINDOWS=0 关闭该行为）
    auto_close = os.environ.get("AUTO_CLOSE_WINDOWS", "1").strip() != "0"
    if auto_close and opened_dir_ids:
        closed = 0
        for dir_id in list(dict.fromkeys(opened_dir_ids)):
            try:
                roxy_close(dir_id)
                closed += 1
            except Exception as e:  # noqa: BLE001
                print(f"关闭窗口失败：dirId={dir_id} err={e}")
        print(f"已请求关闭窗口：{closed}/{len(list(dict.fromkeys(opened_dir_ids)))}")


if __name__ == "__main__":
    main()
