from __future__ import annotations

import csv
import os
import threading
import time
from typing import List, Tuple

from auto_paths import (
    CARDS_FILE,
    EMAIL_URL_FILE,
    GMAIL_FILE,
    LEGACY_GMAIL_FILE,
    URL_FILE,
    USAGE_FILE,
    migrate_legacy_data_files,
)
from auto_types import Card, GmailAccount

_URL_FILE_LOCK = threading.Lock()
_GMAIL_FILE_LOCK = threading.Lock()


def read_lines(path) -> List[str]:
    if not path.exists():
        return []
    return [line.rstrip("\n") for line in path.read_text(encoding="utf-8").splitlines()]


def write_lines(path, lines: List[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # 原子写入：避免多进程/异常中断导致文件被写坏（出现半行/截断，从而引发 TOTP secret “Incorrect padding” 等问题）
    data = "\n".join(lines).rstrip("\n") + ("\n" if lines else "")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(data, encoding="utf-8")
    os.replace(tmp, path)


def _migrate_gmail_txt_to_csv() -> None:
    if GMAIL_FILE.exists() or not LEGACY_GMAIL_FILE.exists():
        return
    rows: List[List[str]] = []
    for raw in read_lines(LEGACY_GMAIL_FILE):
        s = (raw or "").strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split()
        if len(parts) < 3:
            continue
        email, password, totp = parts[0], parts[1], parts[2]
        used = parts[3] if len(parts) >= 4 else "0"
        eligible = parts[4] if len(parts) >= 5 else "0"
        rows.append([email, password, totp, used, eligible])
    GMAIL_FILE.parent.mkdir(parents=True, exist_ok=True)
    with GMAIL_FILE.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["邮箱", "密码", "2fa", "是否已经注册", "是否有资格"])
        writer.writerows(rows)
    os.replace(LEGACY_GMAIL_FILE, LEGACY_GMAIL_FILE.with_suffix(".txt.bak"))


def read_gmail_rows() -> List[List[str]]:
    migrate_legacy_data_files()
    _migrate_gmail_txt_to_csv()
    if not GMAIL_FILE.exists():
        return []
    rows: List[List[str]] = []
    with GMAIL_FILE.open("r", encoding="utf-8", newline="") as f:
        reader = csv.reader(f)
        header_checked = False
        for row in reader:
            if not row:
                continue
            if not header_checked:
                header_checked = True
                if row and row[0].strip().lower() in {"email", "邮箱"}:
                    continue
            # 规范到 5 列：email, password, totp, used, eligible
            parts = [c.strip() for c in row]
            while len(parts) < 5:
                parts.append("")
            rows.append(parts[:5])
    return rows


def write_gmail_rows(rows: List[List[str]]) -> None:
    GMAIL_FILE.parent.mkdir(parents=True, exist_ok=True)
    with GMAIL_FILE.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["邮箱", "密码", "2fa", "是否已经注册", "是否有资格"])
        for row in rows:
            parts = [str(c or "").strip() for c in (row or [])]
            while len(parts) < 5:
                parts.append("")
            writer.writerow(parts[:5])


def reserve_gmail_accounts(count: int) -> Tuple[List[GmailAccount], List[int], List[List[str]]]:
    rows = read_gmail_rows()
    accounts: List[GmailAccount] = []
    indices: List[int] = []
    for idx, parts in enumerate(rows):
        if len(parts) < 3:
            continue
        used_flag = parts[3] if len(parts) >= 4 else ""
        eligible_flag = parts[4] if len(parts) >= 5 else ""
        if used_flag == "1" or eligible_flag == "0":
            continue
        accounts.append(GmailAccount(email=parts[0], password=parts[1], totp_secret=parts[2]))
        indices.append(idx)
        if len(accounts) >= count:
            break
    if len(accounts) < count:
        raise RuntimeError(f"data/gmail.csv 可用账号不足：需要 {count} 个，实际 {len(accounts)} 个")
    return accounts, indices, rows


def reserve_cards(count: int) -> Tuple[List[Card], List[int], List[str]]:
    migrate_legacy_data_files()
    lines = read_lines(CARDS_FILE)
    parsed: List[Tuple[int, Card]] = []
    max_total_uses_per_card = 6
    max_parallel_uses_per_card = 6
    for idx, raw in enumerate(lines):
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split()
        if len(parts) < 3:
            continue
        used_count = 0
        if len(parts) >= 4:
            try:
                used_count = int(parts[3])
            except ValueError:
                used_count = 0
        if used_count >= max_total_uses_per_card:
            continue
        parsed.append((idx, Card(number=parts[0], exp=parts[1], cvv=parts[2], used_count=used_count)))

    if not parsed:
        raise RuntimeError(f"data/cards.txt 没有可用卡（所有卡 used_count>={max_total_uses_per_card} 或格式不正确）")

    # 规则：
    # 1) 每张卡最多累计使用 max_total_uses_per_card 次
    # 2) 同一张卡在“本次运行”最多并发分配 max_parallel_uses_per_card 次
    remaining_by_idx = {idx: max(0, max_total_uses_per_card - c.used_count) for idx, c in parsed}
    total_capacity_this_run = sum(min(rem, max_parallel_uses_per_card) for rem in remaining_by_idx.values())
    if total_capacity_this_run < count:
        raise RuntimeError(
            f"data/cards.txt 可用次数不足：需要 {count} 次，实际本次最多可分配 {total_capacity_this_run} 次"
            f"（每张卡最多 {max_total_uses_per_card} 次；同一张卡本次最多并发 {max_parallel_uses_per_card} 次）"
        )

    cards: List[Card] = []
    indices: List[int] = []
    allocated_this_run_by_idx: dict[int, int] = {}

    pool = [(idx, c) for idx, c in parsed]
    for _ in range(count):
        candidates: List[Tuple[int, int, int, Card]] = []
        for idx, c in pool:
            rem = remaining_by_idx.get(idx, 0)
            if rem <= 0:
                continue
            if int(allocated_this_run_by_idx.get(idx, 0)) >= max_parallel_uses_per_card:
                continue
            # rem 越大越优先；本次已分配次数越小越优先；used_count 越小越优先；idx 越小越优先（保证稳定）
            candidates.append((-rem, int(allocated_this_run_by_idx.get(idx, 0)), c.used_count, idx, c))
        if not candidates:
            break
        candidates.sort()
        _, _, _, pick_idx, pick_card = candidates[0]
        remaining_by_idx[pick_idx] = int(remaining_by_idx.get(pick_idx, 0)) - 1
        allocated_this_run_by_idx[pick_idx] = int(allocated_this_run_by_idx.get(pick_idx, 0)) + 1
        cards.append(pick_card)
        indices.append(pick_idx)

    if len(cards) < count:
        raise RuntimeError(f"data/cards.txt 卡片分配失败：需要 {count} 次，实际分配 {len(cards)} 次")
    return cards, indices, lines


def mark_gmail_used(rows: List[List[str]], idx: int) -> None:
    if idx < 0 or idx >= len(rows):
        return
    parts = [str(c or "").strip() for c in rows[idx]]
    while len(parts) < 5:
        parts.append("")
    # data/gmail.csv 格式：
    # 邮箱,密码,2fa,是否已经注册,是否有资格
    # 是否已经注册: 1=已注册（Phase2 成功）
    # 是否有资格: 1=有资格，0=无资格
    parts[3] = "1"
    if not parts[4]:
        parts[4] = "1"
    rows[idx] = parts[:5]


def mark_gmail_used_and_persist(rows: List[List[str]], idx: int) -> None:
    with _GMAIL_FILE_LOCK:
        mark_gmail_used(rows, idx)
        write_gmail_rows(rows)


def mark_gmail_ineligible(rows: List[List[str]], idx: int) -> None:
    if idx < 0 or idx >= len(rows):
        return
    parts = [str(c or "").strip() for c in rows[idx]]
    while len(parts) < 5:
        parts.append("")
    # 第4列 used 默认 0；第5列 eligible=0
    if not parts[3]:
        parts[3] = "0"
    parts[4] = "0"
    rows[idx] = parts[:5]


def mark_gmail_ineligible_and_persist(rows: List[List[str]], idx: int) -> None:
    with _GMAIL_FILE_LOCK:
        mark_gmail_ineligible(rows, idx)
        write_gmail_rows(rows)


def increment_card_used(lines: List[str], idx: int) -> None:
    parts = lines[idx].strip().split()
    if len(parts) < 3:
        return
    used_count = 0
    if len(parts) >= 4:
        try:
            used_count = int(parts[3])
        except ValueError:
            used_count = 0
        parts[3] = str(used_count + 1)
    else:
        parts.append("1")
    # 保留第5列绑定邮箱（如果有）
    if len(parts) >= 5:
        lines[idx] = " ".join(parts[:5])
    else:
        lines[idx] = " ".join(parts[:4])


def _parse_card_bound_emails(s: str) -> List[str]:
    out: List[str] = []
    for raw in (s or "").split(","):
        e = raw.strip()
        if e and e not in out:
            out.append(e)
    return out


def increment_card_used_and_bind_email(lines: List[str], idx: int, email: str) -> None:
    """
    data/cards.txt 格式（兼容旧格式）：
    number exp cvv [used_count] [bound_emails]

    bound_emails：用英文逗号分隔的邮箱列表（无空格）。
    """
    parts = lines[idx].strip().split()
    if len(parts) < 3:
        return

    # 先自增 used_count（确保第4列存在）
    used_count = 0
    if len(parts) >= 4:
        try:
            used_count = int(parts[3])
        except ValueError:
            used_count = 0
        parts[3] = str(used_count + 1)
    else:
        parts.append("1")

    # 再绑定邮箱到第5列（如果已有则追加去重）
    email = (email or "").strip()
    existing = parts[4] if len(parts) >= 5 else ""
    emails = _parse_card_bound_emails(existing)
    if email and email not in emails:
        emails.append(email)
    if emails:
        if len(parts) >= 5:
            parts[4] = ",".join(emails)
            parts = parts[:5]
        else:
            parts = parts[:4] + [",".join(emails)]
    else:
        parts = parts[:4]

    lines[idx] = " ".join(parts)


def append_url_lines(urls: List[str]) -> None:
    if not urls:
        return
    with _URL_FILE_LOCK:
        URL_FILE.parent.mkdir(parents=True, exist_ok=True)
        with URL_FILE.open("a", encoding="utf-8") as f:
            for url in urls:
                u = (url or "").strip()
                if u:
                    f.write(u + "\n")
            f.flush()


def stable_unique_lines(lines: List[str]) -> List[str]:
    seen: set[str] = set()
    out: List[str] = []
    for line in lines:
        s = (line or "").strip()
        if not s or s in seen:
            continue
        seen.add(s)
        out.append(s)
    return out


def rewrite_url_file(urls: List[str]) -> None:
    with _URL_FILE_LOCK:
        write_lines(URL_FILE, stable_unique_lines(urls))


def append_email_url_rows(rows: List[Tuple[str, str]]) -> None:
    if not rows:
        return
    EMAIL_URL_FILE.parent.mkdir(parents=True, exist_ok=True)
    exists = EMAIL_URL_FILE.exists()
    with EMAIL_URL_FILE.open("a", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        if not exists:
            writer.writerow(["email", "url"])
        for email, url in rows:
            writer.writerow([email, url])


def append_usage_records(rows: List[Tuple[str, str, str]]) -> None:
    if not rows:
        return
    USAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
    exists = USAGE_FILE.exists()
    with USAGE_FILE.open("a", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        if not exists:
            writer.writerow(["proxy_raw", "gmail", "card_number", "ts"])
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        for proxy_raw, gmail, card_number in rows:
            writer.writerow([proxy_raw, gmail, card_number, ts])
