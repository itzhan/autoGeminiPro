from __future__ import annotations

import os
import time

import pyotp
from DrissionPage import Chromium, ChromiumOptions, ChromiumPage

from auto_step import step_pause
from auto_types import Card, NoStudentOfferUrlError, OfferLookupResult, OfferNotAvailableError


def attach_by_port(port: int) -> tuple[Chromium, ChromiumPage]:
    options = ChromiumOptions()
    address = f"127.0.0.1:{port}"
    setter = getattr(options, "set_address", None)
    if callable(setter):
        setter(address)
    else:
        for name in ("set_debug_port", "set_local_port", "set_remote_port"):
            fn = getattr(options, name, None)
            if callable(fn):
                fn(port)
                break
        else:
            if hasattr(options, "port"):
                setattr(options, "port", port)
    browser = Chromium(options)
    tab = browser.latest_tab
    return browser, tab


def window_name_from_email(email: str) -> str:
    email = (email or "").strip()
    if "@" in email:
        return email.split("@", 1)[0].strip() or email
    return email


def totp_now(secret: str) -> str:
    return pyotp.TOTP(secret).now()


def login_google(tab: ChromiumPage, *, email: str, password: str, totp_secret: str) -> None:
    step_pause("准备打开 https://accounts.google.com/")
    tab.get("https://accounts.google.com/")
    step_pause("准备输入邮箱")
    tab.ele("@type=email").input(email)
    step_pause("准备点击邮箱下一步（identifierNext）")
    tab.ele("@id=identifierNext").click()
    time.sleep(3)

    step_pause("准备输入密码")
    tab.ele("@type=password").input(password)
    step_pause("准备点击密码下一步（passwordNext）")
    tab.ele("@id=passwordNext").click()
    time.sleep(3)

    code = totp_now(totp_secret)
    step_pause("准备输入 TOTP")
    tab.ele("@type=tel", timeout=30).input(code)
    step_pause("准备点击 TOTP 下一步（totpNext）")
    tab.ele("@id=totpNext").click()
    time.sleep(3)


def apply_student_offer_get_url(tab: ChromiumPage) -> OfferLookupResult:
    step_pause("准备打开学生优惠页 http://goo.gle/freepro")
    tab.get("http://goo.gle/freepro")
    step_pause("准备查找 Verify eligibility / Get student offer")
    # 正常情况：能拿到 Verify eligibility 的 href（SheerID URL）
    try:
        btn = tab.ele("@aria-label=Verify eligibility", timeout=5)
        url = (btn.attr("href") or "").strip()
        if url:
            return OfferLookupResult(url=url, already_verified=False)
    except Exception:  # noqa: BLE001
        pass

    # 拿不到 URL 时：检查是否“已验证过”（出现一次即可）
    try:
        offers = tab.eles("@text()=Get student offer")
        if offers:
            return OfferLookupResult(url="", already_verified=True)
    except Exception:  # noqa: BLE001
        pass

    # 检查是否明确提示无资格
    try:
        _ = tab.ele("@text()=This offer is not available", timeout=2)
        raise OfferNotAvailableError("This offer is not available（无资格）")
    except OfferNotAvailableError:
        raise
    except Exception:  # noqa: BLE001
        pass

    step_pause("未找到按钮：准备抛错（可先手动检查页面元素/文案）")
    raise NoStudentOfferUrlError("未找到 Verify eligibility / Get student offer（该账号可能无资格或页面结构变化）")


def student_verify_prepare(tab: ChromiumPage) -> None:
    # 直接刷新资格页，在当前标签内操作
    step_pause("准备刷新资格页面")
    tab.refresh()
    time.sleep(2)


def student_verify_continue_after_get_offer(tab: ChromiumPage, card: Card) -> bool:
    # 2) 先 Continue，再出现 Add card
    add_card_btn = None
    try:
        add_card_btn = tab.ele("@text()=Add card", timeout=30)
    except Exception:  # noqa: BLE001
        add_card_btn = None

    if add_card_btn:
        step_pause("准备点击 Add card（直接出现）")
        add_card_btn.click()
    else:
        step_pause("准备点击 Continue")
        tab.ele("@text()=Continue", timeout=30).click()
        time.sleep(5)
        step_pause("准备点击 Add card（Continue 后出现）")
        tab.ele("@text()=Add card", timeout=30).click()

    # 填卡
    zip_code = os.environ.get("BILLING_ZIP", "28211")
    step_pause("准备填写卡号/有效期/CVV/Zip")
    tab.ele("@id=i5", timeout=30).input(card.number)
    tab.ele("@id=i10").input(card.exp)
    tab.ele("@id=i15").input(card.cvv)
    try:
        zip_ele = tab.ele("@id=i25", timeout=2)
    except Exception:  # noqa: BLE001
        zip_ele = None
    if zip_ele:
        zip_ele.input(zip_code)
    
    time.sleep(5)
    save_button = tab.ele('@text()=Save card', timeout=10)
    save_button.click()
    save_button.click()
    time.sleep(10)
    tab.ele("@text()=Subscribe").click()
    time.sleep(10)
    is_suc = tab.ele("@text()=Subscribed", timeout=10)
    if is_suc:
        print("成功")
        return True
    return False


def student_add_card_and_fill_only(tab: ChromiumPage, card: Card) -> bool:
    # 点击 Add card（或 Continue 后再点击），填写卡信息，不保存不提交
    add_card_btn = None
    try:
        add_card_btn = tab.ele("@text()=Add card", timeout=30)
    except Exception:  # noqa: BLE001
        add_card_btn = None

    if add_card_btn:
        step_pause("准备点击 Add card（直接出现）")
        add_card_btn.click()
    else:
        step_pause("准备点击 Continue")
        tab.ele("@text()=Continue", timeout=30).click()
        time.sleep(5)
        step_pause("准备点击 Add card（Continue 后出现）")
        tab.ele("@text()=Add card", timeout=30).click()

    # 填卡
    zip_code = os.environ.get("BILLING_ZIP", "28211")
    step_pause("准备填写卡号/有效期/CVV/Zip")
    tab.ele("@id=i5", timeout=30).input(card.number)
    tab.ele("@id=i10").input(card.exp)
    tab.ele("@id=i15").input(card.cvv)
    try:
        zip_ele = tab.ele("@id=i25", timeout=2)
    except Exception:  # noqa: BLE001
        zip_ele = None
    if zip_ele:
        zip_ele.input(zip_code)

    time.sleep(2)
    return True


def student_verify_with_card_prepare_manual(tab: ChromiumPage, card: Card, *, wait_before_get_offer: bool = True) -> None:
    student_verify_prepare(tab)
    tab.ele("@text()=Get student offer").click()
    time.sleep(10)
    return student_verify_continue_after_get_offer(tab, card)
