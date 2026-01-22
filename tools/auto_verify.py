from __future__ import annotations

from typing import Any, List

from sheerid_verifier import SheerIDVerifier


def verify_sheerid_url(url: str, *, api_key: str, debug: bool = False) -> bool:
    """
    通过 batch.1key.me API 验证 SheerID URL

    Args:
        url: SheerID 验证 URL
        api_key: 1key.me API 密钥
        debug: 是否打印调试信息

    Returns:
        验证是否成功
    """
    verifier = SheerIDVerifier(api_key=api_key, debug=debug)
    # 超时设置：160 次轮询 * 3 秒 = 最多 8 分钟
    success, result = verifier.verify_url(url, max_retries=160, poll_interval=3.0)
    if not success:
        # 构建详细的错误信息
        error_msg = result.get("error", "Unknown error")
        if "message" in result:
            error_msg = f"{error_msg} | message: {result['message']}"
        if "currentStep" in result:
            error_msg = f"{error_msg} | step: {result['currentStep']}"
        if "raw_text" in result and result["raw_text"]:
            error_msg = f"{error_msg} | raw: {result['raw_text'][:100]}..."
        raise RuntimeError(f"SheerID 验证失败: {error_msg}")
    return True


def verify_sheerid_urls(
    urls: List[str], *, api_key: str, debug: bool = False
) -> tuple[dict[str, tuple[bool, str]], dict[str, Any]]:
    """
    批量验证 SheerID URL：每次最多 5 个 verificationId，以减少 /api/batch 计费次数。

    Returns:
        ({url: (success, error_msg)}, summary)
    """
    verifier = SheerIDVerifier(api_key=api_key, debug=debug)
    all_ok, data = verifier.verify_urls(urls, max_batch_size=5, max_retries=160, poll_interval=3.0)
    items = (data or {}).get("items") or []
    out: dict[str, tuple[bool, str]] = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        url = str(it.get("url") or "")
        success = bool(it.get("success"))
        if not url:
            continue
        if success:
            out[url] = (True, "")
        else:
            d = it.get("data")
            err = ""
            if isinstance(d, dict):
                err = str(d.get("error") or d.get("message") or d)[:300]
            else:
                err = str(d)[:300]
            out[url] = (False, err)
    if urls and not out:
        # 兜底：如果返回结构异常，给出统一失败
        for u in urls:
            out[u] = (False, "批量验证返回异常（未获得任何 items）")
    summary = {
        "all_ok": bool(all_ok),
        "total_cost": (data or {}).get("total_cost"),
        "last_quota": (data or {}).get("last_quota"),
        "batches": (data or {}).get("batches") or [],
    }
    _ = all_ok
    return out, summary
