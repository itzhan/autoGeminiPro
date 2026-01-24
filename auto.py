from __future__ import annotations

import os
import sys
import time
import threading
from pathlib import Path
from typing import Any, List, Tuple

BASE_DIR = Path(__file__).resolve().parent
TOOLS_DIR = BASE_DIR / "tools"
if TOOLS_DIR.exists():
    sys.path.insert(0, str(TOOLS_DIR))

from auto_browser import (
    apply_student_offer_get_url,
    attach_by_port,
    student_add_card_and_fill_only,
    student_verify_continue_after_get_offer,
    student_verify_prepare,
    window_name_from_email,
)
from auto_io import (
    append_email_url_rows,
    append_gmail_done_row,
    append_gmail_ineligible_row,
    append_usage_records,
    read_lines,
    read_gmail_rows,
    reserve_cards,
    rewrite_url_file,
    write_lines,
    write_gmail_rows,
    increment_card_used_and_bind_email,
)
from auto_paths import CARDS_FILE, URL_FILE, migrate_legacy_data_files
from auto_runner import run_phase1, run_phase2
from auto_step import set_step_mode, step_pause
from auto_types import GmailAccount, Job
from auto_verify import verify_sheerid_urls
from auto_utils import retry
from sync_ip_and_open_browser import (
    count_available_capacity,
    decrement_use_count_by_proxy_raw,
    ensure_online_and_records,
    load_env_file,
    prepare_ip_and_open_browser_cached,
    roxy_close,
    roxy_close_and_delete,
)


def build_gmail_pool(rows: List[List[str]]) -> List[Tuple[GmailAccount, int, List[str]]]:
    pool: List[Tuple[GmailAccount, int, List[str]]] = []
    for idx, parts in enumerate(rows):
        if len(parts) < 3:
            continue
        pool.append((GmailAccount(email=parts[0], password=parts[1], totp_secret=parts[2]), idx, parts))
    return pool


def open_browser_with_retry(
    *,
    window_name: str,
    max_attempts: int,
    base_delay_s: float,
    backoff: float,
    rows,
    online,
    open_lock: threading.Lock,
) -> Tuple[str, int, Any, Any] | None:
    for attempt in range(1, max_attempts + 1):
        try:
            with open_lock:
                opened = prepare_ip_and_open_browser_cached(rows, online, window_name=window_name)
            if opened is None:
                raise RuntimeError("没有可用的短效IP（在线且每个最多用10次）")
            return opened
        except Exception as e:  # noqa: BLE001
            print(f"打开指纹浏览器失败（{attempt}/{max_attempts}）：{e}")
            if attempt >= max_attempts:
                return None
            time.sleep(base_delay_s * (backoff ** (attempt - 1)))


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

    phase2_choice = input(
        "绑卡模式：输入1=全自动（自动完成 Get student offer + Add card + Subscribe）；回车=半自动（等全部到绑卡页，手动点 Get student offer 后仅 Add card + 填卡，不保存不提交）："
    ).strip()
    phase2_full_auto = (phase2_choice == "1")

    # 本次运行先清空 data/url.txt（保证按行存储且只包含本次抓到的 URL）
    rewrite_url_file([])

    # 1) 准备可用 Gmail 列表（本次运行会按需“跳过并标记无学生优惠 URL 的账号”，继续取下一个）
    gmail_rows = read_gmail_rows()
    gmail_pool = build_gmail_pool(gmail_rows)
    if len(gmail_pool) < concurrency:
        raise RuntimeError(f"data/gmail.csv 可用账号不足：需要 {concurrency} 个，实际 {len(gmail_pool)} 个")

    cards, card_indices, card_lines = reserve_cards(concurrency)

    # 2) 初始化并发任务（每个窗口独立推进 Phase1+Phase2，不相互等待）
    rows, online = ensure_online_and_records(interactive=True, needed=concurrency)
    opened_dir_ids: List[Any] = []
    ok2: List[Job] = []
    manual_submit_jobs: List[Job] = []
    bad1: List[Job] = []
    bad2: List[Job] = []
    ineligible_rows: List[Tuple[int, List[str]]] = []

    open_lock = threading.Lock()
    pool_lock = threading.Lock()
    list_lock = threading.Lock()
    email_url_lock = threading.Lock()
    verify_lock = threading.Lock()
    phase2_cond = threading.Condition()
    phase2_go = threading.Event()
    phase2_ready = 0
    phase2_skipped = 0

    auto_verify_inline = auto_verify_enabled and (os.environ.get("AUTO_VERIFY_INLINE", "1").strip() != "0")

    def pop_next_gmail() -> Tuple[GmailAccount, int, List[str]] | None:
        with pool_lock:
            if not gmail_pool:
                return None
            return gmail_pool.pop(0)

    def mark_ineligible(idx: int, row: List[str]) -> None:
        with list_lock:
            ineligible_rows.append((idx, row))

    def mark_bad1(job: Job) -> None:
        with list_lock:
            bad1.append(job)

    def mark_bad2(job: Job) -> None:
        with list_lock:
            bad2.append(job)

    def mark_ok2(job: Job) -> None:
        with list_lock:
            ok2.append(job)

    def mark_manual_submit(job: Job) -> None:
        with list_lock:
            manual_submit_jobs.append(job)

    def mark_phase2_ready() -> None:
        nonlocal phase2_ready
        with phase2_cond:
            phase2_ready += 1
            phase2_cond.notify_all()

    def mark_phase2_skipped() -> None:
        nonlocal phase2_skipped
        with phase2_cond:
            phase2_skipped += 1
            phase2_cond.notify_all()

    def add_opened_dir(dir_id: Any) -> None:
        with list_lock:
            opened_dir_ids.append(dir_id)

    def remove_opened_dir(dir_id: Any) -> None:
        with list_lock:
            try:
                if dir_id in opened_dir_ids:
                    opened_dir_ids.remove(dir_id)
            except Exception:
                pass

    def worker(slot_idx: int, init_item: Tuple[GmailAccount, int, List[str]], card, card_line_idx: int) -> None:
        item = init_item
        while item is not None:
            gmail, gmail_line_idx, gmail_row = item
            win_name = window_name_from_email(gmail.email)
            opened = open_browser_with_retry(
                window_name=win_name,
                max_attempts=max_attempts,
                base_delay_s=base_delay_s,
                backoff=backoff,
                rows=rows,
                online=online,
                open_lock=open_lock,
            )
            if opened is None:
                print(f"[{slot_idx}] 指纹浏览器连续打开失败，跳过该账号：{gmail.email}")
                mark_bad1(
                    Job(
                        idx=slot_idx,
                        proxy_raw="",
                        port=0,
                        dir_id="",
                        gmail=gmail,
                        gmail_line_idx=gmail_line_idx,
                        card=card,
                        card_line_idx=card_line_idx,
                        error_phase1="打开指纹浏览器失败",
                    )
                )
                if not phase2_full_auto:
                    mark_phase2_skipped()
                return

            proxy_raw, port, dir_id, _open_data = opened
            print(f"[{slot_idx}] 已打开：port={port} dirId={dir_id} proxy_raw={proxy_raw}")
            add_opened_dir(dir_id)
            step_pause(f"[{slot_idx}] 指纹浏览器已打开（port={port}）")

            job = Job(
                idx=slot_idx,
                proxy_raw=proxy_raw,
                port=int(port),
                dir_id=dir_id,
                gmail=gmail,
                gmail_line_idx=gmail_line_idx,
                card=card,
                card_line_idx=card_line_idx,
            )

            job = run_phase1(
                job,
                max_attempts=max_attempts,
                base_delay_s=base_delay_s,
                backoff=backoff,
                api_key=api_key,
                debug=debug,
                auto_verify=auto_verify_inline,
            )

            if job.phase1_ok and (job.offer_url or job.offer_already_verified):
                if job.offer_url:
                    with email_url_lock:
                        append_email_url_rows([(job.gmail.email, job.offer_url)])
                if job.error_sheerid_auto_verify:
                    print(
                        f"[{job.idx}] SheerID 自动验证失败（已跳过，改为人工完成）：{job.gmail.email} err={job.error_sheerid_auto_verify}"
                    )
                if job.offer_already_verified:
                    print(f"[{job.idx}] 已出现 Get student offer（视为已验证，无需 URL）：{job.gmail.email}")

                if not auto_verify_enabled and job.offer_url and not job.offer_already_verified:
                    with verify_lock:
                        input(f"[{job.idx}] 请先手动完成验证：{job.offer_url} 完成后回车继续 Phase2：")

                if phase2_full_auto:
                    job = run_phase2(
                        job,
                        max_attempts=max_attempts,
                        base_delay_s=base_delay_s,
                        backoff=backoff,
                        wait_before_get_offer=step_mode,
                    )
                    if job.phase2_ok:
                        mark_ok2(job)
                    else:
                        print(f"[{job.idx}] Phase2 失败：{job.gmail.email} err={job.error_phase2}")
                        mark_bad2(job)
                    return

                try:
                    _, tab = retry(
                        f"[{job.idx}] 二次接管浏览器 port={job.port}",
                        lambda: attach_by_port(int(job.port)),
                        max_attempts=max_attempts,
                        base_delay_s=base_delay_s,
                        backoff=backoff,
                    )
                    retry(
                        f"[{job.idx}] 准备绑卡页面",
                        lambda: student_verify_prepare(tab),
                        max_attempts=max_attempts,
                        base_delay_s=base_delay_s,
                        backoff=backoff,
                    )
                    job.phase2_ready_for_manual = True
                    mark_phase2_ready()
                except Exception as e:  # noqa: BLE001
                    job.phase2_ok = False
                    job.phase2_ready_for_manual = False
                    job.phase2_prepare_failed = True
                    job.error_phase2 = str(e)
                    print(f"[{job.idx}] Phase2 准备失败：{job.gmail.email} err={job.error_phase2}")
                    mark_bad2(job)
                    mark_phase2_skipped()
                    return

                phase2_go.wait()
                try:
                    _, tab = retry(
                        f"[{job.idx}] 二次接管浏览器 port={job.port}",
                        lambda: attach_by_port(int(job.port)),
                        max_attempts=max_attempts,
                        base_delay_s=base_delay_s,
                        backoff=backoff,
                    )
                    ok = retry(
                        f"[{job.idx}] Add card / 填卡 {job.gmail.email}",
                        lambda: student_add_card_and_fill_only(tab, job.card),
                        max_attempts=max_attempts,
                        base_delay_s=base_delay_s,
                        backoff=backoff,
                    )
                    job.phase2_ok = bool(ok)
                    if not job.phase2_ok:
                        job.error_phase2 = "Add card / 填卡 未完成"
                except Exception as e:  # noqa: BLE001
                    job.phase2_ok = False
                    job.error_phase2 = str(e)

                if job.phase2_ok:
                    mark_manual_submit(job)
                else:
                    print(f"[{job.idx}] Phase2 失败：{job.gmail.email} err={job.error_phase2}")
                    mark_bad2(job)
                return

            if job.phase1_offer_not_available:
                print(f"[{job.idx}] 提示无资格（This offer is not available），将标记无资格并回收窗口/次数：{job.gmail.email}")
                mark_ineligible(gmail_line_idx, gmail_row)
            elif job.phase1_no_offer_url:
                print(f"[{job.idx}] 未获取到学生优惠 URL，将标记该账号为无资格并切换下一个：{job.gmail.email}")
                mark_ineligible(gmail_line_idx, gmail_row)
            else:
                print(f"[{job.idx}] Phase1 失败：{job.gmail.email} err={job.error_phase1}")
                mark_bad1(job)
                if not phase2_full_auto:
                    mark_phase2_skipped()
                return

            old_dir_id = job.dir_id
            old_proxy_raw = job.proxy_raw
            try:
                roxy_close_and_delete(old_dir_id)
            except Exception as e:  # noqa: BLE001
                print(f"[{job.idx}] 删除窗口失败（忽略继续）：dirId={old_dir_id} err={e}")
            try:
                decrement_use_count_by_proxy_raw(old_proxy_raw)
            except Exception as e:  # noqa: BLE001
                print(f"[{job.idx}] 回滚 IP 次数失败（忽略继续）：proxy_raw={old_proxy_raw} err={e}")
            remove_opened_dir(old_dir_id)

            item = pop_next_gmail()
            if item is None:
                print(f"[{job.idx}] 已无更多可用账号可切换，保留为 Phase1 失败")
                mark_bad1(job)
                if not phase2_full_auto:
                    mark_phase2_skipped()
                return

    initial_items: List[Tuple[GmailAccount, int, List[str]]] = []
    for _ in range(concurrency):
        nxt = pop_next_gmail()
        if not nxt:
            break
        initial_items.append(nxt)

    if len(initial_items) < concurrency:
        raise RuntimeError(f"data/gmail.csv 可用账号不足：需要 {concurrency} 个，实际 {len(initial_items)} 个")

    from concurrent.futures import ThreadPoolExecutor, as_completed

    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as ex:
        futures = []
        for i in range(concurrency):
            futures.append(ex.submit(worker, i, initial_items[i], cards[i], card_indices[i]))
        if not phase2_full_auto:
            with phase2_cond:
                while (phase2_ready + phase2_skipped) < len(futures):
                    phase2_cond.wait()
            if phase2_ready > 0:
                input(
                    f"半自动模式：已有 {phase2_ready} 个窗口到达绑卡页。请先逐个点击 Get student offer，然后回车继续："
                )
            phase2_go.set()
        for fut in as_completed(futures):
            _ = fut.result()

    if not phase2_full_auto and manual_submit_jobs:
        input(
            f"半自动模式：已完成 Add card/填卡 {len(manual_submit_jobs)} 个窗口。请你手动提交订阅后回车，程序将全部记为完成："
        )
        for j in manual_submit_jobs:
            j.phase2_ok = True
            j.error_phase2 = ""
            mark_ok2(j)

    # 统一整理并覆盖写一次：顺序稳定、去重，也能消除重试导致的潜在重复
    rewrite_url_file(read_lines(URL_FILE))

    # 5) 统一落盘：把完成账号移入 gmail_done.csv，并写 data/usage_record.csv
    for j in ok2:
        increment_card_used_and_bind_email(card_lines, j.card_line_idx, j.gmail.email)

    done_pairs = {(j.gmail_line_idx, j.card.number) for j in ok2}
    for idx, card_number in sorted(done_pairs, reverse=True):
        if 0 <= idx < len(gmail_rows):
            append_gmail_done_row(gmail_rows[idx], card_number)
            gmail_rows[idx] = []

    for idx, row in sorted(ineligible_rows, reverse=True):
        if 0 <= idx < len(gmail_rows):
            append_gmail_ineligible_row(row)
            gmail_rows[idx] = []

    gmail_rows = [row for row in gmail_rows if row]
    write_gmail_rows(gmail_rows)
    write_lines(CARDS_FILE, card_lines)
    append_usage_records([(j.proxy_raw, j.gmail.email, j.card.number) for j in ok2])

    print(f"本次完成：成功 {len(ok2)} / {concurrency}")

    # 记录完成后自动关闭并删除所有已打开窗口（可通过 AUTO_CLOSE_WINDOWS=0 关闭该行为）
    auto_close = os.environ.get("AUTO_CLOSE_WINDOWS", "1").strip() != "0"
    if auto_close and opened_dir_ids:
        closed = 0
        for dir_id in list(dict.fromkeys(opened_dir_ids)):
            try:
                roxy_close_and_delete(dir_id)
                closed += 1
            except Exception as e:  # noqa: BLE001
                print(f"关闭并删除窗口失败：dirId={dir_id} err={e}")
        print(f"已请求关闭并删除窗口：{closed}/{len(list(dict.fromkeys(opened_dir_ids)))}")


if __name__ == "__main__":
    main()
