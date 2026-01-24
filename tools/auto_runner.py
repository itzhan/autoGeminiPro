from __future__ import annotations

import os
import time
from typing import Callable, List, Optional, Tuple, Type

from auto_browser import (
    apply_student_offer_get_url,
    attach_by_port,
    login_google,
    student_verify_with_card_prepare_manual,
)
from auto_io import append_url_lines
from auto_step import step_pause
from auto_types import Job, NoStudentOfferUrlError, OfferNotAvailableError
from auto_utils import retry
from auto_verify import verify_sheerid_urls


def _is_no_student_offer_url_error(exc: BaseException) -> bool:
    cur: Optional[BaseException] = exc
    seen: set[int] = set()
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, NoStudentOfferUrlError):
            return True
        cur = cur.__cause__ or cur.__context__
    return False


def _is_offer_not_available_error(exc: BaseException) -> bool:
    cur: Optional[BaseException] = exc
    seen: set[int] = set()
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, OfferNotAvailableError):
            return True
        cur = cur.__cause__ or cur.__context__
    return False


def _auto_verify_job(job: Job, *, api_key: str, debug: bool) -> None:
    if not api_key or not job.offer_url or job.offer_already_verified:
        return
    for attempt in range(1, 4):
        try:
            result_map, summary = verify_sheerid_urls([job.offer_url], api_key=api_key, debug=debug)
            ok, err = result_map.get(job.offer_url, (False, "未返回该 URL 的结果"))
            job.sheerid_auto_verify_ok = ok
            job.error_sheerid_auto_verify = "" if ok else err
            if ok:
                try:
                    _, tab = attach_by_port(int(job.port))
                    tab.refresh()
                    time.sleep(2)
                except Exception:
                    pass
                try:
                    total_cost = summary.get("total_cost")
                    last_quota = summary.get("last_quota")
                    if total_cost is not None or last_quota is not None:
                        print(f"[{job.idx}] 验证消耗：cost={total_cost} 剩余quota={last_quota}")
                except Exception:
                    pass
                break
        except Exception as e:  # noqa: BLE001
            job.sheerid_auto_verify_ok = False
            job.error_sheerid_auto_verify = str(e)

        # 失败则刷新页面重试（最多 3 次）
        try:
            _, tab = attach_by_port(int(job.port))
            tab.refresh()
            time.sleep(2)
            url = apply_student_offer_get_url(tab)
            job.offer_url = url.url
            job.offer_already_verified = bool(url.already_verified)
            if job.offer_already_verified:
                job.sheerid_auto_verify_ok = True
                job.error_sheerid_auto_verify = ""
                break
            if not job.offer_url:
                job.error_sheerid_auto_verify = "刷新后未获取到 URL"
        except Exception as e:  # noqa: BLE001
            job.error_sheerid_auto_verify = f"刷新后获取 URL 失败：{e}"

    if not job.sheerid_auto_verify_ok:
        print(f"[{job.idx}] SheerID 自动验证失败：{job.gmail.email} err={job.error_sheerid_auto_verify}")


def run_phase1(
    job: Job,
    *,
    max_attempts: int,
    base_delay_s: float,
    backoff: float,
    api_key: str,
    debug: bool,
    auto_verify: bool = False,
) -> Job:
    try:
        step_pause(f"[{job.idx}] Phase1 开始")
        get_url_max_attempts = int(os.environ.get("AUTO_RETRY_GET_URL_MAX", "2"))
        get_url_max_attempts = max(1, min(get_url_max_attempts, max_attempts))
        _, tab = retry(
            f"[{job.idx}] 接管浏览器 port={job.port}",
            lambda: attach_by_port(int(job.port)),
            max_attempts=max_attempts,
            base_delay_s=base_delay_s,
            backoff=backoff,
        )
        retry(
            f"[{job.idx}] 登录 Google {job.gmail.email}",
            lambda: login_google(tab, email=job.gmail.email, password=job.gmail.password, totp_secret=job.gmail.totp_secret),
            max_attempts=max_attempts,
            base_delay_s=base_delay_s,
            backoff=backoff,
        )
        step_pause(f"[{job.idx}] 已完成登录，准备获取学生优惠 URL")
        url = retry(
            f"[{job.idx}] 获取学生优惠 URL",
            lambda: apply_student_offer_get_url(tab),
            max_attempts=get_url_max_attempts,
            base_delay_s=base_delay_s,
            backoff=backoff,
        )
        job.offer_url = url.url
        job.offer_already_verified = bool(url.already_verified)
        if job.offer_url:
            # 立刻把 URL 写入 data/url.txt（并发安全），避免后续步骤失败导致 URL 丢失
            append_url_lines([job.offer_url])

        # 用户要求：如果能看到 Get student offer，直接视为“已验证”，无需 URL
        if job.offer_already_verified:
            job.sheerid_auto_verify_ok = True
        elif auto_verify and api_key:
            _auto_verify_job(job, api_key=api_key, debug=debug)

        step_pause(f"[{job.idx}] Phase1 结束（成功）")
        job.phase1_ok = True
    except Exception as e:  # noqa: BLE001
        job.phase1_ok = False
        job.phase1_no_offer_url = _is_no_student_offer_url_error(e)
        job.phase1_offer_not_available = _is_offer_not_available_error(e)
        job.error_phase1 = str(e)
    return job


def run_phase2(
    job: Job,
    *,
    max_attempts: int,
    base_delay_s: float,
    backoff: float,
    wait_before_get_offer: bool = True,
) -> Job:
    try:
        step_pause(f"[{job.idx}] Phase2 开始")
        phase2_prepare_max_attempts = int(os.environ.get("AUTO_RETRY_PHASE2_PREP_MAX", "2"))
        phase2_prepare_max_attempts = max(1, min(phase2_prepare_max_attempts, max_attempts))
        _, tab = retry(
            f"[{job.idx}] 二次接管浏览器 port={job.port}",
            lambda: attach_by_port(int(job.port)),
            max_attempts=max_attempts,
            base_delay_s=base_delay_s,
            backoff=backoff,
        )
        try:
            ok = retry(
                f"[{job.idx}] 学生验证/绑卡 {job.gmail.email}",
                lambda: student_verify_with_card_prepare_manual(tab, job.card, wait_before_get_offer=wait_before_get_offer),
                max_attempts=phase2_prepare_max_attempts,
                base_delay_s=base_delay_s,
                backoff=backoff,
            )
            job.phase2_ready_for_manual = False
            job.phase2_prepare_failed = False
            job.phase2_ok = bool(ok)
        except Exception as e:  # noqa: BLE001
            # 用户要求：准备阶段出错也直接转人工（仍进入统一暂停），回车后算成功并记录次数
            job.phase2_ready_for_manual = False
            job.phase2_prepare_failed = True
            job.phase2_ok = False
            job.error_phase2 = str(e)
    except Exception as e:  # noqa: BLE001
        job.phase2_ok = False
        job.phase2_ready_for_manual = False
        job.phase2_prepare_failed = False
        job.error_phase2 = str(e)
    return job


def run_in_threads(
    jobs: List[Job],
    worker: Callable[[Job], Job],
    *,
    concurrency: int,
    sequential: bool = False,
) -> List[Job]:
    from concurrent.futures import ThreadPoolExecutor, as_completed

    results: List[Job] = []
    if sequential:
        for j in jobs:
            results.append(worker(j))
        results.sort(key=lambda j: j.idx)
        return results
    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as ex:
        futures = [ex.submit(worker, j) for j in jobs]
        for fut in as_completed(futures):
            results.append(fut.result())
    results.sort(key=lambda j: j.idx)
    return results
