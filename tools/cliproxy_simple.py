from __future__ import annotations

import urllib.parse
import urllib.request
from typing import Any


class ClipProxyError(RuntimeError):
    pass


def build_buy_ip_url(
    *,
    key: str,
    port: int = 443,
    num: int = 1,
    country: str = "US",
    state: str | None = None,
    city: str | None = None,
    type: int = 2,
    format: str = "n",
    ips: str | None = None,
    base_url: str = "https://ipapi.cliproxy.com",
) -> str:
    """
    构造“购买/提取 IP”的请求 URL（官方：/start）。
    例：Missoula,Montana,US => country=US&state=Montana&city=Missoula
    """
    params: dict[str, Any] = {
        "key": key,
        "port": int(port),
        "num": int(num),
        "type": int(type),
        "format": format,
        "country": country,
    }
    if state:
        params["state"] = state
    if city:
        params["city"] = city
    if ips:
        params["ips"] = ips

    return f"{base_url.rstrip('/')}/start?{urllib.parse.urlencode(params)}"


def buy_ip(
    *,
    key: str,
    port: int = 443,
    num: int = 1,
    country: str = "US",
    state: str | None = "Montana",
    city: str | None = "Missoula",
    type: int = 2,
    format: str = "n",
    ips: str | None = None,
    timeout_s: float = 20.0,
    base_url: str = "https://ipapi.cliproxy.com",
) -> str:
    """
    发送购买 IP 请求，并原样返回 ClipProxy 的响应文本。
    """
    url = build_buy_ip_url(
        key=key,
        port=port,
        num=num,
        country=country,
        state=state,
        city=city,
        type=type,
        format=format,
        ips=ips,
        base_url=base_url,
    )
    return http_get_text(url, timeout_s=timeout_s)


def build_online_url(*, key: str, base_url: str = "https://ipapi.cliproxy.com") -> str:
    """
    构造“查询当前所有在线代理”的请求 URL（官方：/online）。
    """
    return f"{base_url.rstrip('/')}/online?{urllib.parse.urlencode({'key': key})}"


def list_online_ips(*, key: str, timeout_s: float = 20.0, base_url: str = "https://ipapi.cliproxy.com") -> str:
    """
    查询现有所有 IP（在线代理），并原样返回响应文本。
    """
    url = build_online_url(key=key, base_url=base_url)
    return http_get_text(url, timeout_s=timeout_s)


def http_get_text(url: str, *, timeout_s: float) -> str:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data = resp.read()
            charset = resp.headers.get_content_charset() or "utf-8"
            return data.decode(charset, errors="replace").strip()
    except Exception as e:  # noqa: BLE001
        raise ClipProxyError(f"请求失败: {url} ({e})") from e


if __name__ == "__main__":
    # 用法示例：直接运行会打印“购买结果”和“在线列表”
    KEY = "Your Key"

    # 1) 购买/提取 1 个 Missoula,Montana,US（type=2 => host:port:user:password）
    buy_result = buy_ip(
        key=KEY,
        port=443,
        num=1,
        country="US",
        state="Montana",
        city="Missoula",
        type=2,
        ips=None,  # 需要的话传 "12.12.12.12" 或 "12.12.12.12,12.12.12.13"
    )
    print(buy_result)

    # 2) 查询现有所有在线 IP（代理列表）
    online_result = list_online_ips(key=KEY)
    print(online_result)
