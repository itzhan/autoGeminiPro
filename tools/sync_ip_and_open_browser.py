#!/usr/bin/env python3
from __future__ import annotations

import csv
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR.parent / "data"
LEGACY_RECORD_CSV = BASE_DIR.parent / "record.csv"
RECORD_CSV = DATA_DIR / "record.csv"


def migrate_legacy_record_csv() -> None:
    """
    兼容旧目录结构：把历史的 record.csv 从脚本目录迁移到 data/ 下。
    如果新路径已存在则不会覆盖。
    """
    if RECORD_CSV.exists() or not LEGACY_RECORD_CSV.exists():
        return
    RECORD_CSV.parent.mkdir(parents=True, exist_ok=True)
    os.replace(LEGACY_RECORD_CSV, RECORD_CSV)


class ClipProxyError(RuntimeError):
    pass


class RoxyError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProxyInfo:
    proxy_raw: str
    host: str
    port: int
    username: str
    password: str

    @property
    def record_key(self) -> str:
        # data/record.csv 以 proxy_raw 作为唯一键
        return self.proxy_raw.strip()


def load_env_file() -> None:
    """
    从 .env 读取必要变量（不覆盖已存在的 os.environ）。
    优先主目录 .env，其次当前目录 .env，再次 ../claude/.env（与你让参考的 claude 脚本一致）。
    """
    here = Path(__file__).resolve().parent
    candidates = [here.parent / ".env", here / ".env", here.parent / "claude" / ".env"]
    for path in candidates:
        if not path.exists():
            continue
        try:
            for raw in path.read_text(encoding="utf-8").splitlines():
                s = raw.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
        except Exception:
            continue


# -------------------------
# ClipProxy：购买/同步短效 IP
# -------------------------


def http_get_text(url: str, timeout_s: float = 20.0) -> str:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data = resp.read()
            charset = resp.headers.get_content_charset() or "utf-8"
            return data.decode(charset, errors="replace").strip()
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise ClipProxyError("HTTP %s: %s" % (exc.code, body.strip() or "<empty>")) from None
    except Exception as e:  # noqa: BLE001
        raise ClipProxyError("请求失败: %s (%s)" % (url, e)) from e


def build_cliproxy_online_url(base_url: str, key: str) -> str:
    return "%s/online?%s" % (base_url.rstrip("/"), urllib.parse.urlencode({"key": key}))


def build_cliproxy_buy_url(
    base_url: str,
    *,
    key: str,
    port: int,
    num: int,
    country: str,
    state: str,
    city: str,
    type: int,
    format: str,
    ips: str,
) -> str:
    params: Dict[str, Any] = {
        "key": key,
        "port": int(port),
        "num": int(num),
        "country": country,
        "type": int(type),
        "format": format,
    }
    if state:
        params["state"] = state
    if city:
        params["city"] = city
    if ips:
        params["ips"] = ips
    return "%s/start?%s" % (base_url.rstrip("/"), urllib.parse.urlencode(params))


def fetch_online_proxies() -> List[ProxyInfo]:
    base_url = os.environ.get("CLIPROXY_BASE_URL", "https://ipapi.cliproxy.com")
    key = os.environ.get("CLIPROXY_KEY", "").strip()
    if not key:
        raise ClipProxyError("缺少 CLIPROXY_KEY（请在 .env 配置）")

    url = build_cliproxy_online_url(base_url, key)
    text = http_get_text(url, timeout_s=float(os.environ.get("CLIPROXY_TIMEOUT_S", "20")))

    if os.environ.get("CLIPROXY_DEBUG", "").strip() == "1":
        preview = text[:800] + ("..." if len(text) > 800 else "")
        print("ClipProxy /online 原始返回预览：%s" % preview)

    try:
        obj: Any = json.loads(text)
    except Exception:
        raise ClipProxyError("ClipProxy /online 返回非 JSON：%s" % (text[:200] + ("..." if len(text) > 200 else ""))) from None

    if not isinstance(obj, dict):
        raise ClipProxyError("ClipProxy /online JSON 结构异常")

    code = obj.get("code")
    if code != 0:
        raise ClipProxyError("ClipProxy /online 返回错误：code=%s body=%s" % (code, text[:200]))

    items = obj.get("list")
    if not isinstance(items, list):
        raise ClipProxyError("ClipProxy /online 缺少 list 字段或类型错误")

    uniq: Dict[str, ProxyInfo] = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        host_port = str(it.get("host_port") or "").strip()
        user = str(it.get("user") or "").strip()
        password = str(it.get("password") or "").strip()
        if not host_port or ":" not in host_port:
            continue
        host, port_str = host_port.rsplit(":", 1)
        if not port_str.isdigit():
            continue
        port = int(port_str)

        proxy_raw = host_port
        if user and password:
            # 对应 ClipProxy type=2：host:port:user:password
            proxy_raw = "%s:%s:%s" % (host_port, user, password)

        p = ProxyInfo(proxy_raw=proxy_raw, host=host, port=port, username=user, password=password)
        uniq[p.record_key] = p

    return list(uniq.values())


def buy_one_proxy() -> str:
    """
    没有可用 IP 时触发购买（按 env 参数），返回 ClipProxy 原始响应文本（便于你排查）。
    """
    base_url = os.environ.get("CLIPROXY_BASE_URL", "https://ipapi.cliproxy.com")
    key = os.environ.get("CLIPROXY_KEY", "").strip()
    if not key:
        raise ClipProxyError("缺少 CLIPROXY_KEY（请在 .env 配置）")

    port = int(os.environ.get("CLIPROXY_PORT", "443"))
    num = int(os.environ.get("CLIPROXY_NUM", "1"))
    country = os.environ.get("CLIPROXY_COUNTRY", "US")
    state = os.environ.get("CLIPROXY_STATE", "Montana")
    city = os.environ.get("CLIPROXY_CITY", "Missoula")
    type_ = int(os.environ.get("CLIPROXY_TYPE", "2"))
    fmt = os.environ.get("CLIPROXY_FORMAT", "n")
    ips = os.environ.get("CLIPROXY_IPS", "")

    url = build_cliproxy_buy_url(
        base_url,
        key=key,
        port=port,
        num=num,
        country=country,
        state=state,
        city=city,
        type=type_,
        format=fmt,
        ips=ips,
    )
    return http_get_text(url, timeout_s=float(os.environ.get("CLIPROXY_TIMEOUT_S", "20")))


# -------------------------
# data/record.csv：记录与使用次数
# -------------------------

@dataclass
class RecordEntry:
    use_count: int = 0
    disabled: int = 0
    last_error: str = ""
    last_checked_at: str = ""


def load_records() -> Dict[str, RecordEntry]:
    migrate_legacy_record_csv()
    if not RECORD_CSV.exists():
        return {}
    rows: Dict[str, RecordEntry] = {}
    with RECORD_CSV.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for r in reader:
            proxy_raw = (r.get("proxy_raw") or "").strip()
            if not proxy_raw:
                continue
            try:
                used = int((r.get("use_count") or "0").strip() or "0")
            except ValueError:
                used = 0
            try:
                disabled = int((r.get("disabled") or "0").strip() or "0")
            except ValueError:
                disabled = 0
            last_error = str(r.get("last_error") or "").strip()
            last_checked_at = str(r.get("last_checked_at") or "").strip()
            rows[proxy_raw] = RecordEntry(
                use_count=used,
                disabled=disabled,
                last_error=last_error,
                last_checked_at=last_checked_at,
            )
    return rows


def save_records(rows: Dict[str, RecordEntry]) -> None:
    migrate_legacy_record_csv()
    RECORD_CSV.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["proxy_raw", "use_count", "disabled", "last_checked_at", "last_error"]
    tmp = RECORD_CSV.with_name(RECORD_CSV.name + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        # 保持原有顺序：从文件读取的顺序 + 新增条目追加到末尾（避免“随机插入位置”）
        for proxy_raw in rows.keys():
            ent = rows[proxy_raw]
            writer.writerow(
                {
                    "proxy_raw": proxy_raw,
                    "use_count": str(int(ent.use_count)),
                    "disabled": str(int(ent.disabled)),
                    "last_checked_at": str(ent.last_checked_at or ""),
                    "last_error": str(ent.last_error or "")[:500],
                }
            )
    os.replace(tmp, RECORD_CSV)


def sync_records_with_online(online: List[ProxyInfo]) -> Tuple[Dict[str, RecordEntry], int]:
    rows = load_records()
    added = 0
    online_keys = {p.record_key for p in online}
    # 清理非 online 的记录
    if rows:
        for k in list(rows.keys()):
            if k not in online_keys:
                rows.pop(k, None)
    for p in online:
        k = p.record_key
        if k in rows:
            continue
        rows[k] = RecordEntry()
        added += 1
    if added > 0 or not RECORD_CSV.exists() or online_keys:
        save_records(rows)
    return rows, added


def _proxy_url_for_test(p: ProxyInfo) -> str:
    if p.username and p.password:
        user = urllib.parse.quote(p.username, safe="")
        pwd = urllib.parse.quote(p.password, safe="")
        return f"http://{user}:{pwd}@{p.host}:{p.port}"
    return f"http://{p.host}:{p.port}"


def mark_proxy_disabled(rows: Dict[str, RecordEntry], proxy_raw: str, reason: str) -> None:
    ent = rows.get(proxy_raw) or RecordEntry()
    ent.disabled = 1
    ent.last_error = (reason or "")[:500]
    ent.last_checked_at = time.strftime("%Y-%m-%d %H:%M:%S")
    rows[proxy_raw] = ent
    save_records(rows)


def pick_available_proxy(rows: Dict[str, RecordEntry], online: List[ProxyInfo]) -> Optional[ProxyInfo]:
    # 以 proxy_raw 为主键去重（同一个字符串只出现一次）
    online_by_raw: Dict[str, ProxyInfo] = {}
    for p in online:
        online_by_raw[p.record_key] = p

    candidates: List[Tuple[int, ProxyInfo]] = []
    for proxy_raw, p in online_by_raw.items():
        ent = rows.get(proxy_raw) or RecordEntry()
        if int(ent.disabled) == 1:
            continue
        used = int(ent.use_count)
        if used >= 10:
            continue
        candidates.append((used, p))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0])
    return candidates[0][1]


def pick_working_proxy(rows: Dict[str, RecordEntry], online: List[ProxyInfo]) -> Optional[ProxyInfo]:
    # 兼容旧调用：不再做“可用性测试”，直接挑选可用次数未超限且未 disabled 的 IP
    return pick_available_proxy(rows, online)


def increment_use_count(rows: Dict[str, RecordEntry], proxy: ProxyInfo) -> None:
    k = proxy.record_key
    ent = rows.get(k) or RecordEntry()
    ent.use_count = int(ent.use_count) + 1
    rows[k] = ent
    save_records(rows)


def count_available_capacity(rows: Dict[str, RecordEntry], online: List[ProxyInfo]) -> int:
    online_by_raw: Dict[str, ProxyInfo] = {}
    for p in online:
        online_by_raw[p.record_key] = p
    cnt = 0
    for proxy_raw in online_by_raw.keys():
        ent = rows.get(proxy_raw) or RecordEntry()
        if int(ent.disabled) == 1:
            continue
        used = int(ent.use_count)
        if used >= 10:
            continue
        cnt += max(0, 10 - used)
    return cnt


def decrement_use_count_by_proxy_raw(proxy_raw: str) -> None:
    """
    回滚一次 use_count（不小于 0）。用于“窗口创建后发现账号无资格，需要撤销本次 IP 次数占用”的场景。
    """
    k = (proxy_raw or "").strip()
    if not k:
        return
    rows = load_records()
    ent = rows.get(k) or RecordEntry()
    try:
        ent.use_count = max(0, int(ent.use_count) - 1)
    except Exception:
        ent.use_count = 0
    rows[k] = ent
    save_records(rows)


# -------------------------
# RoxyBrowser：创建并打开指纹浏览器
# -------------------------


def http_request_json(method: str, url: str, payload: Optional[dict] = None, timeout_s: float = 30.0, headers: Optional[dict] = None) -> dict:
    data = None
    h = {"Accept": "application/json"}
    if headers:
        h.update(headers)
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            body = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RoxyError("HTTP %s: %s" % (exc.code, body.strip() or "<empty>")) from None
    except urllib.error.URLError as exc:
        raise RoxyError("请求失败: %s" % exc) from None

    if not body.strip():
        raise RoxyError("接口返回空响应")
    try:
        obj = json.loads(body)
    except json.JSONDecodeError:
        raise RoxyError("API 返回非 JSON: %s" % body) from None
    if not isinstance(obj, dict):
        raise RoxyError("API 返回异常")
    return obj


def ensure_ok(resp: dict) -> None:
    if resp.get("code") != 0:
        raise RoxyError(resp.get("msg") or "API 调用失败")


def load_roxy_config() -> Dict[str, Any]:
    """
    尝试读取 ../claude/data/config.json（如果你本机已有 RoxyBrowser 配置）。
    同时支持 env 覆盖：
    - ROXY_API_BASE, ROXY_TOKEN, ROXY_WORKSPACE_ID, ROXY_PROJECT_ID, ROXY_DEFAULT_PROXY_CATEGORY
    """
    here = Path(__file__).resolve().parent
    cfg_path = here.parent / "claude" / "data" / "config.json"
    cfg: Dict[str, Any] = {}
    if cfg_path.exists():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8")) or {}
        except Exception:
            cfg = {}

    api_base = os.environ.get("ROXY_API_BASE") or cfg.get("api_base") or "http://127.0.0.1:50000"
    token = os.environ.get("ROXY_TOKEN") or cfg.get("token") or ""
    workspace_id = os.environ.get("ROXY_WORKSPACE_ID") or cfg.get("workspaceId")
    project_id = os.environ.get("ROXY_PROJECT_ID") or cfg.get("projectId")
    proxy_category = os.environ.get("ROXY_DEFAULT_PROXY_CATEGORY") or cfg.get("default_proxy_category") or "SOCKS5"

    return {
        "api_base": str(api_base).rstrip("/"),
        "token": str(token),
        "workspaceId": workspace_id,
        "projectId": project_id,
        "default_proxy_category": proxy_category,
    }


def api_headers(cfg: Dict[str, Any]) -> Dict[str, str]:
    headers: Dict[str, str] = {}
    token = (cfg.get("token") or "").strip()
    if token:
        headers["token"] = token
    return headers


def resolve_workspace(cfg: Dict[str, Any]) -> Tuple[Any, Any]:
    if cfg.get("workspaceId"):
        return cfg.get("workspaceId"), cfg.get("projectId")

    url = cfg["api_base"] + "/browser/workspace?" + urllib.parse.urlencode({"page_index": 1, "page_size": 50})
    resp = http_request_json("GET", url, headers=api_headers(cfg))
    ensure_ok(resp)
    data = resp.get("data") or {}
    rows = data.get("rows") or []
    if not rows:
        raise RoxyError("未获取到工作空间，请配置 ROXY_WORKSPACE_ID 或完善 ../claude/data/config.json")
    workspace = rows[0]
    workspace_id = workspace.get("id")
    project_id = None
    projects = workspace.get("project_details") or []
    if projects:
        project_id = projects[0].get("projectId")
    return workspace_id, project_id


def to_roxy_proxy_info(proxy: ProxyInfo, default_category: str) -> dict:
    return {
        "proxyMethod": "custom",
        "proxyCategory": default_category,
        "ipType": "IPV4",
        "host": proxy.host,
        "port": str(proxy.port),
        "proxyUserName": proxy.username or "",
        "proxyPassword": proxy.password or "",
    }


def roxy_create_open_print_port(proxy: ProxyInfo, *, window_name: str | None = None) -> Tuple[int, Any, Any]:
    """
    创建并打开指纹浏览器窗口，打印端口；不做 close/delete。
    返回 (port, dir_id, open_resp_data)
    """
    cfg = load_roxy_config()
    workspace_id, project_id = resolve_workspace(cfg)

    name = (window_name or "").strip() or ("debug_%s_%s" % (int(time.time()), proxy.host.replace(".", "_")))
    payload = {
        "workspaceId": workspace_id,
        "windowName": name,
        "windowRemark": name,
        "proxyInfo": to_roxy_proxy_info(proxy, cfg["default_proxy_category"]),
    }
    if project_id:
        payload["projectId"] = project_id

    create_url = cfg["api_base"] + "/browser/create"
    created = http_request_json("POST", create_url, payload=payload, headers=api_headers(cfg))
    ensure_ok(created)
    data = created.get("data") or created
    dir_id = (data.get("dirId") or data.get("dir_id") or created.get("dirId"))
    if not dir_id:
        raise RoxyError("创建窗口成功但未返回 dirId")

    open_url = cfg["api_base"] + "/browser/open"
    opened = http_request_json(
        "POST",
        open_url,
        payload={"workspaceId": workspace_id, "dirId": dir_id, "args": []},
        headers=api_headers(cfg),
    )
    ensure_ok(opened)
    open_data = opened.get("data") or {}
    http_addr = open_data.get("http") or ""
    if ":" not in http_addr:
        raise RoxyError("已打开窗口但未解析到端口，http=%s" % http_addr)
    port = int(str(http_addr).split(":")[-1])

    print("指纹浏览器已打开：dirId=%s port=%s http=%s ws=%s" % (dir_id, port, http_addr, open_data.get("ws") or ""))
    return port, dir_id, open_data


def roxy_close(dir_id: Any) -> None:
    """
    参考 ../claude/roxy_window_manager.py 的 close_window：POST /browser/close
    """
    if not dir_id:
        return
    cfg = load_roxy_config()
    close_url = cfg["api_base"] + "/browser/close"
    resp = http_request_json("POST", close_url, payload={"dirId": dir_id}, headers=api_headers(cfg))
    ensure_ok(resp)


def roxy_delete(workspace_id: Any, dir_ids: List[Any]) -> None:
    """
    参考 ../claude/roxy_window_manager.py 的 delete_windows：POST /browser/delete
    """
    if not dir_ids:
        return
    cfg = load_roxy_config()
    delete_url = cfg["api_base"] + "/browser/delete"
    resp = http_request_json("POST", delete_url, payload={"workspaceId": workspace_id, "dirIds": list(dir_ids)}, headers=api_headers(cfg))
    ensure_ok(resp)


def roxy_close_and_delete(dir_id: Any) -> None:
    """
    关闭并删除指纹窗口（尽量清理干净，避免残留占用）。
    """
    if not dir_id:
        return
    cfg = load_roxy_config()
    workspace_id, _project_id = resolve_workspace(cfg)
    try:
        roxy_close(dir_id)
    except Exception:
        pass
    roxy_delete(workspace_id, [dir_id])


def main() -> None:
    load_env_file()

    proxy_raw, port, dir_id, _open_data = prepare_ip_and_open_browser(interactive=True)
    print("已打开指纹浏览器：proxy_raw=%s port=%s dirId=%s" % (proxy_raw, port, dir_id))
    # 按你要求：程序退出即可，不关闭浏览器


def prepare_ip_and_open_browser(*, interactive: bool = True, window_name: str | None = None) -> Tuple[str, int, Any, Any]:
    """
    给 auto.py 复用：同步在线 IP -> 选择未超过 3 次的 IP（无则可选购买） -> 打开指纹浏览器并返回端口。
    返回：(proxy_raw, port, dir_id, open_data)
    """
    # 1) 同步当前在线短效 IP 到 record.csv
    online = fetch_online_proxies()
    rows, added = sync_records_with_online(online)
    print("同步完成：online=%d 新增=%d record=%d -> %s" % (len(online), added, len(rows), str(RECORD_CSV)))

    # 2) 选择一个“use_count < 10”的在线 IP
    chosen = pick_available_proxy(rows, online)
    if chosen is None:
        if not interactive:
            raise ClipProxyError("没有可用的短效IP（在线且每个最多用10次）")
        ans = input("没有可用的短效IP（在线且每个最多用10次）。是否购买？输入1购买，其它退出：").strip()
        if ans != "1":
            raise ClipProxyError("用户选择不购买")
        buy_resp = buy_one_proxy()
        print("购买接口返回：%s" % (buy_resp[:200] + ("..." if len(buy_resp) > 200 else "")))

        # 购买后再同步一次
        online = fetch_online_proxies()
        rows, added = sync_records_with_online(online)
        print("二次同步：online=%d 新增=%d record=%d" % (len(online), added, len(rows)))
        chosen = pick_available_proxy(rows, online)
        if chosen is None:
            raise ClipProxyError("仍然没有可用IP，请检查 ClipProxy 返回/地区参数/配额")

    # 3) 创建并打开指纹浏览器，成功后再记一次使用次数
    port, dir_id, open_data = roxy_create_open_print_port(chosen, window_name=window_name)
    increment_use_count(rows, chosen)
    ent = rows.get(chosen.record_key) or RecordEntry()
    print("已记录使用次数：%s use_count=%s/10" % (chosen.record_key, ent.use_count))

    return chosen.proxy_raw, int(port), dir_id, open_data


def ensure_online_and_records(*, interactive: bool, needed: int) -> Tuple[Dict[str, RecordEntry], List[ProxyInfo]]:
    online = fetch_online_proxies()
    rows, added = sync_records_with_online(online)
    print("同步完成：online=%d 新增=%d record=%d -> %s" % (len(online), added, len(rows), str(RECORD_CSV)))

    if needed <= 0:
        return rows, online

    available = count_available_capacity(rows, online)
    if available >= needed:
        return rows, online

    if not interactive:
        raise ClipProxyError("没有可用的短效IP（在线且每个最多用10次）")

    ans = input("没有足够的短效IP余量（在线且每个最多用10次）。是否购买？输入1购买，其它退出：").strip()
    if ans != "1":
        raise ClipProxyError("用户选择不购买")
    buy_resp = buy_one_proxy()
    print("购买接口返回：%s" % (buy_resp[:200] + ("..." if len(buy_resp) > 200 else "")))

    # 购买后再同步一次
    online = fetch_online_proxies()
    rows, added = sync_records_with_online(online)
    print("二次同步：online=%d 新增=%d record=%d" % (len(online), added, len(rows)))
    available = count_available_capacity(rows, online)
    if available < needed:
        raise ClipProxyError("仍然没有足够可用IP，请检查 ClipProxy 返回/地区参数/配额")

    return rows, online


def prepare_ip_and_open_browser_cached(
    rows: Dict[str, RecordEntry],
    online: List[ProxyInfo],
    *,
    window_name: str | None = None,
) -> Tuple[str, int, Any, Any] | None:
    chosen = pick_available_proxy(rows, online)
    if chosen is None:
        return None
    port, dir_id, open_data = roxy_create_open_print_port(chosen, window_name=window_name)
    increment_use_count(rows, chosen)
    ent = rows.get(chosen.record_key) or RecordEntry()
    print("已记录使用次数：%s use_count=%s/10" % (chosen.record_key, ent.use_count))
    return chosen.proxy_raw, int(port), dir_id, open_data


if __name__ == "__main__":
    main()
