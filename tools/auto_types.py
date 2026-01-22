from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class GmailAccount:
    email: str
    password: str
    totp_secret: str


@dataclass(frozen=True)
class Card:
    number: str
    exp: str
    cvv: str
    used_count: int


@dataclass
class Job:
    idx: int
    proxy_raw: str
    port: int
    dir_id: Any
    gmail: GmailAccount
    gmail_line_idx: int
    card: Card
    card_line_idx: int
    offer_url: str = ""
    offer_already_verified: bool = False
    phase1_ok: bool = False
    phase1_no_offer_url: bool = False
    phase1_offer_not_available: bool = False
    sheerid_auto_verify_ok: bool = False
    phase2_ok: bool = False
    phase2_ready_for_manual: bool = False
    phase2_prepare_failed: bool = False
    error_phase1: str = ""
    error_sheerid_auto_verify: str = ""
    error_phase2: str = ""


class NoStudentOfferUrlError(RuntimeError):
    pass


class OfferNotAvailableError(RuntimeError):
    pass


@dataclass(frozen=True)
class OfferLookupResult:
    url: str
    already_verified: bool
