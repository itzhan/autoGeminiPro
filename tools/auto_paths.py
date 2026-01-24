from __future__ import annotations

import os
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"

LEGACY_GMAIL_FILE = ROOT_DIR / "gmail.txt"
LEGACY_CARDS_FILE = ROOT_DIR / "cards.txt"
LEGACY_URL_FILE = ROOT_DIR / "url.txt"
LEGACY_EMAIL_URL_FILE = ROOT_DIR / "email_url.csv"
LEGACY_USAGE_FILE = ROOT_DIR / "usage_record.csv"

GMAIL_FILE = DATA_DIR / "gmail.csv"
GMAIL_DONE_FILE = DATA_DIR / "gmail_done.csv"
GMAIL_INELIGIBLE_FILE = DATA_DIR / "gmail_ineligible.csv"
CARDS_FILE = DATA_DIR / "cards.txt"
URL_FILE = DATA_DIR / "url.txt"
EMAIL_URL_FILE = DATA_DIR / "email_url.csv"
USAGE_FILE = DATA_DIR / "usage_record.csv"


def migrate_legacy_data_files() -> None:
    """
    兼容旧目录结构：把历史的 txt/csv 从脚本目录迁移到 data/ 下。
    如果新路径已存在则不会覆盖。
    """
    pairs = [
        (LEGACY_CARDS_FILE, CARDS_FILE),
        (LEGACY_URL_FILE, URL_FILE),
        (LEGACY_EMAIL_URL_FILE, EMAIL_URL_FILE),
        (LEGACY_USAGE_FILE, USAGE_FILE),
    ]
    for old, new in pairs:
        if new.exists() or not old.exists():
            continue
        new.parent.mkdir(parents=True, exist_ok=True)
        os.replace(old, new)
