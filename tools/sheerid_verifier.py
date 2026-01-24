"""SheerID 自动验证模块 - 通过 batch.1key.me API"""

import json
import os
import re
import subprocess
import tempfile
import time
import warnings
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlparse

warnings.filterwarnings(
    "ignore",
    message=r"urllib3 v2 only supports OpenSSL 1\.1\.1\+",
)

import requests


class SheerIDVerifier:
    """SheerID 验证器"""

    BASE_URL = "https://batch.1key.me"
    HOME_URL = f"{BASE_URL}/"
    HEADERS = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
    }
    CSRF_TTL_S = 60 * 30  # 避免长时间运行时 token 过期；30 分钟刷新一次

    def __init__(self, api_key: str = "", debug: bool = False):
        self.session = requests.Session()
        self.session.headers.update(self.HEADERS)
        self.api_key = api_key
        self.debug = debug
        self.status_log = os.environ.get("SHEERID_STATUS_LOG", "0").strip() == "1"
        self.csrf_token: str = (os.environ.get("SHEERID_CSRF_TOKEN", "") or "").strip()
        self._csrf_acquired_at: float = time.time() if self.csrf_token else 0.0
        self._curl_cookiejar_path: Optional[str] = None

        # 可选：从浏览器复制 Cookie（少数情况下 CSRF 与 Cookie/会话强绑定，手动注入可救急）
        manual_cookie = (os.environ.get("SHEERID_COOKIE", "") or "").strip()
        if manual_cookie:
            self.session.headers["Cookie"] = manual_cookie

        # 默认绕过系统代理，避免本机代理导致抓不到 CSRF 或 SSE 被缓冲
        self.curl_no_proxy = os.environ.get("SHEERID_CURL_NO_PROXY", "1").strip() == "1"
        # 手动强制优先走 curl（可绕过本机 Python/LibreSSL TLS 兼容性问题）
        self.prefer_curl = os.environ.get("SHEERID_PREFER_CURL", "0").strip() == "1"

    def _log(self, message: str) -> None:
        if self.debug:
            print(f"[SheerID] {message}")

    def _status(self, message: str) -> None:
        if self.debug or self.status_log:
            print(f"[SheerID][status] {message}")

    def extract_verification_id(self, url: str) -> Optional[str]:
        """从 SheerID URL 提取 verificationId"""
        try:
            parsed = urlparse(url)
            query_params = parse_qs(parsed.query)
            verification_ids = query_params.get("verificationId", [])
            if verification_ids:
                vid = verification_ids[0].strip()
                self._log(f"提取 verificationId: {vid}")
                return vid
            return None
        except Exception as e:
            self._log(f"提取 verificationId 失败: {e}")
            return None

    def _extract_csrf_token_from_html(self, html: str) -> Optional[str]:
        m = re.search(r'window\.CSRF_TOKEN\s*=\s*"([^"]+)"', html or "")
        if not m:
            return None
        token = (m.group(1) or "").strip()
        return token or None

    def _curl_get_text(self, url: str, timeout_s: int = 30) -> str:
        """
        用 curl 拉取文本（用于 Python TLS/SSL 无法连上时的兜底）。
        注意：不在命令行参数中暴露敏感数据。
        """
        cmd = ["curl", "-sS", "--max-time", str(int(timeout_s))]
        if self.curl_no_proxy:
            cmd.extend(["--noproxy", "*"])
        cmd.append(url)
        self._log(f"curl GET: {url}")
        p = subprocess.run(cmd, check=False, capture_output=True, text=True)
        if p.returncode != 0:
            err = (p.stderr or "").strip()
            raise RuntimeError(f"curl GET 失败: rc={p.returncode} err={err[:300]}")
        return p.stdout or ""

    def _ensure_curl_cookiejar(self) -> str:
        if self._curl_cookiejar_path:
            return self._curl_cookiejar_path
        f = tempfile.NamedTemporaryFile(prefix="sheerid_cj_", suffix=".txt", delete=False)
        f.close()
        self._curl_cookiejar_path = f.name
        return self._curl_cookiejar_path

    def _curl_get_text_with_cookiejar(self, url: str, *, timeout_s: int = 30) -> str:
        cookiejar = self._ensure_curl_cookiejar()
        cmd = ["curl", "-sS", "--max-time", str(int(timeout_s)), "-c", cookiejar, "-b", cookiejar]
        if self.curl_no_proxy:
            cmd.extend(["--noproxy", "*"])
        cmd.append(url)
        self._log(f"curl GET(+cookiejar): {url}")
        p = subprocess.run(cmd, check=False, capture_output=True, text=True)
        if p.returncode != 0:
            err = (p.stderr or "").strip()
            raise RuntimeError(f"curl GET 失败: rc={p.returncode} err={err[:300]}")
        return p.stdout or ""

    def _curl_post_stream_text(
        self,
        url: str,
        *,
        headers: Dict[str, str],
        payload: Dict,
        timeout_s: int,
        use_cookiejar: bool = False,
    ) -> str:
        """
        用 curl 发 POST 并读取 SSE 文本（兜底用）。
        - 通过 stdin 传 JSON，避免把 API key 暴露到进程参数里
        """
        cmd = ["curl", "-sS", "-N", "--max-time", str(int(timeout_s))]
        if use_cookiejar:
            cookiejar = self._ensure_curl_cookiejar()
            cmd.extend(["-c", cookiejar, "-b", cookiejar])
        if self.curl_no_proxy:
            cmd.extend(["--noproxy", "*"])
        for k, v in headers.items():
            cmd.extend(["-H", f"{k}: {v}"])
        cmd.extend(["--data-binary", "@-", url])
        body = json.dumps(payload, ensure_ascii=False)
        self._log(f"curl POST(SSE): {url}")
        p = subprocess.run(cmd, input=body, check=False, capture_output=True, text=True)
        if p.returncode != 0:
            err = (p.stderr or "").strip()
            raise RuntimeError(f"curl POST 失败: rc={p.returncode} err={err[:300]}")
        return p.stdout or ""

    def _curl_post_json(
        self,
        url: str,
        *,
        headers: Dict[str, str],
        payload: Dict,
        timeout_s: int,
        use_cookiejar: bool = False,
    ) -> Dict:
        cmd = ["curl", "-sS", "--max-time", str(int(timeout_s))]
        if use_cookiejar:
            cookiejar = self._ensure_curl_cookiejar()
            cmd.extend(["-c", cookiejar, "-b", cookiejar])
        if self.curl_no_proxy:
            cmd.extend(["--noproxy", "*"])
        for k, v in headers.items():
            cmd.extend(["-H", f"{k}: {v}"])
        cmd.extend(["--data-binary", "@-", url])
        body = json.dumps(payload, ensure_ascii=False)
        self._log(f"curl POST(JSON): {url}")
        p = subprocess.run(cmd, input=body, check=False, capture_output=True, text=True)
        if p.returncode != 0:
            err = (p.stderr or "").strip()
            raise RuntimeError(f"curl POST 失败: rc={p.returncode} err={err[:300]}")
        raw = (p.stdout or "").strip()
        try:
            return json.loads(raw) if raw else {}
        except Exception:
            return {"error": "响应不是 JSON", "raw_head": raw[:300]}

    def get_csrf_token(self, *, force_refresh: bool = False, prefer_curl: bool = False) -> Optional[str]:
        """
        获取 CSRF token（从首页 HTML 提取 window.CSRF_TOKEN）
        注意：CSRF 往往与 Cookie/会话绑定，必须“先 GET 首页，再用同一会话 Cookie 去 POST”。
        """
        prefer_curl = prefer_curl or self.prefer_curl
        now = time.time()
        if (
            self.csrf_token
            and not force_refresh
            and self._csrf_acquired_at > 0
            and (now - self._csrf_acquired_at) < self.CSRF_TTL_S
        ):
            self._log(f"复用 CSRF token: {self.csrf_token[:20]}...")
            return self.csrf_token

        def fetch_via_requests() -> Optional[str]:
            try:
                resp = self.session.get(
                    self.HOME_URL,
                    headers={
                        **self.HEADERS,
                        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    },
                    timeout=30,
                )
                self._log(f"GET / 状态码: {resp.status_code}")
                resp.raise_for_status()
                token = self._extract_csrf_token_from_html(resp.text)
                if token:
                    return token
                self._log(f"未在 HTML 中找到 CSRF_TOKEN，预览: {(resp.text or '')[:300]}")
            except Exception as e:
                if isinstance(e, requests.exceptions.SSLError):
                    self.prefer_curl = True
                self._log(f"requests 获取 CSRF 失败: {e}")
            return None

        def fetch_via_curl() -> Optional[str]:
            try:
                html = self._curl_get_text_with_cookiejar(self.HOME_URL, timeout_s=30)
                token = self._extract_csrf_token_from_html(html)
                if token:
                    return token
                self._log(f"curl HTML 未找到 CSRF_TOKEN，预览: {(html or '')[:300]}")
            except Exception as e:
                self._log(f"curl 获取 CSRF 失败: {e}")
            return None

        token = fetch_via_curl() if prefer_curl else fetch_via_requests()
        if not token:
            token = fetch_via_requests() if prefer_curl else fetch_via_curl()
        if not token:
            return None

        self.csrf_token = token
        self._csrf_acquired_at = now
        self._log(f"获取 CSRF token 成功: {self.csrf_token[:20]}...")
        return self.csrf_token

    def _parse_sse_data_lines(self, text: str) -> Tuple[Optional[int], list]:
        # 兼容旧代码：返回 (expected_total, results)
        meta, results = self._parse_sse_stream_text(text)
        expected_total = None
        try:
            if isinstance(meta, dict) and "total" in meta:
                expected_total = int(meta.get("total"))  # type: ignore[arg-type]
        except Exception:
            expected_total = None
        return expected_total, results

    def _parse_sse_stream_text(self, text: str) -> Tuple[Dict[str, Any], list]:
        """
        解析 /api/batch 返回的 SSE 文本（兼容新版文档的 event:start/end 元数据）。

        - 元数据示例：{"total":1,"current_quota":99,"cost":1} 或 {"completed":1,"total":1}
        - 结果事件示例：{"verificationId":"vid_123","currentStep":"success","message":"Verified"}
        """
        meta: Dict[str, Any] = {}
        results: list = []
        for raw in (text or "").splitlines():
            line = raw.strip("\r\n")
            if not line or not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if not data or data == "[DONE]":
                continue
            try:
                obj = json.loads(data)
            except Exception:
                continue
            # 新版文档：start/end 的 meta 也放在 data: JSON 里
            if isinstance(obj, dict) and "total" in obj and "verificationId" not in obj and "currentStep" not in obj:
                meta.update(obj)
                continue
            results.append(obj)
        return meta, results

    def batch_verify(self, verification_ids: list) -> Tuple[bool, Dict]:
        """批量验证（最多 5 个）"""
        csrf = self.get_csrf_token()
        if not csrf:
            return False, {
                "error": "获取 CSRF token 失败",
                "hint": "请先确保可访问 https://batch.1key.me/（HTML 内应包含 window.CSRF_TOKEN）。必要时可设置环境变量 SHEERID_CSRF_TOKEN / SHEERID_COOKIE 手动注入。",
            }

        headers = {
            **self.HEADERS,
            "Content-Type": "application/json",
            "X-CSRF-Token": csrf,
            "Origin": self.BASE_URL,
            "Referer": f"{self.BASE_URL}/",
            "Accept": "text/event-stream",
        }

        payload = {
            "verificationIds": verification_ids[:5],
            "hCaptchaToken": self.api_key or "",
            "useLucky": False,
            "programId": ""
        }

        self._log(f"发送验证请求: verificationIds={verification_ids}")
        url = f"{self.BASE_URL}/api/batch"

        def run_curl_sse() -> Tuple[bool, Dict]:
            csrf2 = self.get_csrf_token(force_refresh=True, prefer_curl=True)
            if csrf2:
                headers["X-CSRF-Token"] = csrf2
            text = self._curl_post_stream_text(
                url,
                headers=headers,
                payload=payload,
                timeout_s=120,
                use_cookiejar=True,
            )
            meta, results = self._parse_sse_stream_text(text)
            if results:
                return True, {"results": results, "meta": meta}

            stripped = (text or "").strip()
            if stripped and not stripped.lstrip().startswith("data:"):
                try:
                    obj = json.loads(stripped)
                    if isinstance(obj, dict):
                        return False, {"error": obj.get("error") or "API 返回非 SSE JSON", **obj}
                    return False, {"error": "API 返回非 SSE JSON", "raw": obj}
                except Exception:
                    pass

            error_detail = "未收到验证结果（curl 未拿到结果事件）"
            if isinstance(meta, dict) and "total" in meta:
                error_detail += f" [total={meta.get('total')}, actual_results=0]"
            if isinstance(meta, dict) and "cost" in meta:
                error_detail += f" [cost={meta.get('cost')}]"
            error_detail += f" [raw_text_length={len(text)}, text_preview={text[:200] if text else 'empty'}]"
            return False, {"error": error_detail, "raw_text": text[:500] if text else ""}

        if self.prefer_curl:
            self._log("已启用 curl 优先模式，直接使用 curl 请求 /api/batch")
            return run_curl_sse()

        try:
            # SSE：官方说返回 text/event-stream
            # 典型事件顺序：
            # - data: {"total": 1}
            # - data: {verificationId,currentStep,message,checkToken?}
            # - data: {"completed": ... , "total": ...}
            #
            # 所以不要只取第一条事件；需要跳过 meta 事件并拿到“结果事件”。
            try:
                resp = self.session.post(
                    url,
                    json=payload,
                    headers=headers,
                    stream=True,
                    timeout=120,
                )

                self._log(f"HTTP 状态码: {resp.status_code}")
                self._log(f"Content-Type: {resp.headers.get('Content-Type', 'unknown')}")

                # 检查是否被重定向到错误页面
                if resp.status_code >= 300 and resp.status_code < 400:
                    location = resp.headers.get('Location', '')
                    self._log(f"收到重定向: {location}")
                    return False, {
                        "error": f"API 返回重定向（状态码 {resp.status_code}）",
                        "location": location,
                        "hint": "可能 CSRF token 已过期或 API key 无效"
                    }

                # 检查是否返回 HTML 而不是 SSE
                content_type = resp.headers.get('Content-Type', '')
                if 'html' in content_type.lower():
                    preview = resp.text[:500] if hasattr(resp, 'text') else 'N/A'
                    self._log(f"收到 HTML 响应而不是 SSE，预览: {preview}")
                    return False, {
                        "error": "API 返回 HTML 页面而不是 SSE 流",
                        "content_type": content_type,
                        "status_code": resp.status_code,
                        "hint": "可能 CSRF token 已过期、API 访问被阻止，或需要登录",
                        "html_preview": preview
                    }

                resp.raise_for_status()

                meta: Dict[str, Any] = {}
                results: list = []
                all_raw_lines: list = []  # 记录所有原始行用于调试

                for raw in resp.iter_lines(decode_unicode=True):
                    if not raw:
                        continue
                    line = raw.strip()
                    all_raw_lines.append(line)  # 保存原始行

                    if not line.startswith("data:"):
                        # SSE event/id 等字段，新版文档包含 event:start/end；无需当作错误
                        self._log(f"跳过非 data 行: {line}")
                        continue
                    data = line[5:].strip()
                    if not data or data == "[DONE]":
                        self._log(f"跳过空/结束行: {line}")
                        continue

                    self._log(f"收到 SSE data: {data}")

                    try:
                        obj = json.loads(data)
                    except Exception as e:
                        self._log(f"JSON 解析失败: {e} | data: {data}")
                        continue

                    # 新版文档：start/end 的 meta 会带 total/current_quota/cost/completed 等字段
                    if isinstance(obj, dict) and "total" in obj and "currentStep" not in obj and "verificationId" not in obj:
                        meta.update(obj)
                        self._log(f"收到元数据: {obj}")
                        continue

                    results.append(obj)
                    if isinstance(obj, dict):
                        self._log(f"收到结果: {obj.get('currentStep', 'unknown')} - {obj.get('message', '')}")

                    if "total" in meta:
                        try:
                            expected_total = int(meta.get("total"))  # type: ignore[arg-type]
                        except Exception:
                            expected_total = None
                    else:
                        expected_total = None
                    if expected_total is not None and len(results) >= expected_total:
                        break

                # 合并所有原始行
                raw_response = "\n".join(all_raw_lines)
                self._log(f"SSE 完整原始响应:\n{raw_response}")

                if results:
                    return True, {"results": results, "meta": meta}

                # 详细错误信息
                error_detail = "未收到验证结果（SSE 未返回包含 currentStep/verificationId 的 data 事件）"
                if "total" in meta:
                    error_detail += f" [total={meta.get('total')}, actual_results=0]"
                if "cost" in meta:
                    error_detail += f" [cost={meta.get('cost')}]"
                self._log(f"验证失败详情: {error_detail}")
                return False, {
                    "error": error_detail,
                    "raw_response": raw_response,
                    "all_lines_count": len(all_raw_lines)
                }
            except Exception as e:
                # 兜底：如果 requests 因 TLS/SSL 问题无法读取 SSE，用 curl 继续
                if isinstance(e, requests.exceptions.SSLError):
                    self.prefer_curl = True
                self._log(f"requests SSE 失败，尝试 curl 兜底: {e}")
                return run_curl_sse()

        except Exception as e:
            self._log(f"验证请求失败: {e}")
            return False, {"error": str(e)}

    def check_status(self, check_token: str) -> Tuple[bool, Dict]:
        """检查验证状态（轮询 pending）"""
        payload = {"checkToken": check_token}
        try:
            url = f"{self.BASE_URL}/api/check-status"
            if self.prefer_curl:
                data = self._curl_post_json(
                    url,
                    headers={**self.HEADERS, "Content-Type": "application/json"},
                    payload=payload,
                    timeout_s=30,
                )
            else:
                try:
                    resp = self.session.post(url, json=payload, timeout=30)
                    resp.raise_for_status()
                    data = resp.json()
                except Exception as e:
                    if isinstance(e, requests.exceptions.SSLError):
                        self.prefer_curl = True
                    self._log(f"requests check-status 失败，尝试 curl 兜底: {e}")
                    data = self._curl_post_json(
                        url,
                        headers={**self.HEADERS, "Content-Type": "application/json"},
                        payload=payload,
                        timeout_s=30,
                    )

            current_step = data.get("currentStep", "")
            self._status(f"{current_step} - {data.get('message', '')}")

            if current_step in ["success", "error"]:
                return True, data
            return False, data

        except Exception as e:
            self._log(f"状态检查失败: {e}")
            return False, {"error": str(e)}

    def cancel_verification(self, verification_id: str) -> Tuple[bool, Dict]:
        """取消挂起的验证（/api/cancel）"""
        verification_id = (verification_id or "").strip()
        if not verification_id:
            return False, {"error": "verificationId 不能为空"}

        csrf = self.get_csrf_token()
        if not csrf:
            return False, {"error": "获取 CSRF token 失败"}

        url = f"{self.BASE_URL}/api/cancel"
        payload = {"verificationId": verification_id}
        headers = {**self.HEADERS, "Content-Type": "application/json", "X-CSRF-Token": csrf, "Origin": self.BASE_URL, "Referer": f"{self.BASE_URL}/"}

        try:
            if self.prefer_curl:
                data = self._curl_post_json(url, headers=headers, payload=payload, timeout_s=30)
                return True, data if isinstance(data, dict) else {"raw": data}
            try:
                resp = self.session.post(url, json=payload, headers=headers, timeout=30)
                resp.raise_for_status()
                data = resp.json()
                return True, data if isinstance(data, dict) else {"raw": data}
            except Exception as e:
                if isinstance(e, requests.exceptions.SSLError):
                    self.prefer_curl = True
                self._log(f"requests cancel 失败，尝试 curl 兜底: {e}")
                data = self._curl_post_json(url, headers=headers, payload=payload, timeout_s=30)
                return True, data if isinstance(data, dict) else {"raw": data}
        except Exception as e:  # noqa: BLE001
            return False, {"error": str(e)}

    def verify_url(self, sheerid_url: str, max_retries: int = 160, poll_interval: float = 3.0) -> Tuple[bool, Dict]:
        """
        完整验证流程

        Args:
            sheerid_url: SheerID URL
            max_retries: pending 状态最大轮询次数（默认 160 次 * 3 秒 = 8 分钟）
            poll_interval: 轮询间隔（秒）

        Returns:
            (成功标志, 结果数据)
        """
        verification_id = self.extract_verification_id(sheerid_url)
        if not verification_id:
            return False, {"error": "无法提取 verificationId", "url": sheerid_url}

        success, result = self.batch_verify([verification_id])
        if not success:
            return False, result

        if "results" not in result or not result["results"]:
            return False, {"error": "未知响应格式", "raw": result}

        # batch SSE 可能先给 meta（如 {"total":1}），所以优先找“真正结果事件”
        results = result["results"]
        first_result = None
        for item in results:
            if isinstance(item, dict) and ("currentStep" in item or "verificationId" in item or "checkToken" in item):
                first_result = item
                break
        if first_result is None:
            # 兜底：至少返回第一条
            first_result = results[0]

        current_step = first_result.get("currentStep", "") if isinstance(first_result, dict) else ""

        # 特殊情况：目标 verificationId 已经处于 success，batch 逻辑期望 collectStudentPersonalInfo 时会返回 error
        # 这类情况下，从业务角度“已验证完成”可以视为成功，避免脚本把已验证账号当失败。
        if (
            isinstance(first_result, dict)
            and first_result.get("currentStep") == "error"
            and isinstance(first_result.get("message"), str)
            and "Unexpected verification step: success" in first_result.get("message", "")
        ):
            normalized = dict(first_result)
            normalized["currentStep"] = "success"
            normalized["message"] = f"Already verified: {first_result.get('message')}"
            return True, normalized

        # pending 状态 → 轮询
        if current_step == "pending" and isinstance(first_result, dict) and "checkToken" in first_result:
            check_token = first_result["checkToken"]
            self._log(f"pending 状态，开始轮询（最多 {max_retries} 次）...")
            cancel_after = int(os.environ.get("SHEERID_PENDING_CANCEL_AFTER", "40"))
            cancel_after = max(1, min(cancel_after, max_retries))
            max_resubmit = int(os.environ.get("SHEERID_MAX_RESUBMIT", "2"))
            max_resubmit = max(0, max_resubmit)
            resubmit_count = 0
            pending_count = 0

            for retry in range(max_retries):
                time.sleep(poll_interval)
                done, status = self.check_status(check_token)

                if done:
                    return status.get("currentStep") == "success", status

                if "checkToken" in status:
                    check_token = status["checkToken"]

                pending_count += 1
                self._status(f"pending 轮询 {retry + 1}/{max_retries}")

                if pending_count >= cancel_after and resubmit_count < max_resubmit:
                    resubmit_count += 1
                    pending_count = 0
                    ok_cancel, cancel_resp = self.cancel_verification(verification_id)
                    self._status(f"pending 超时，已取消并准备重提 (ok={ok_cancel})")
                    self._log(f"cancel 响应: {cancel_resp}")
                    ok2, batch_resp2 = self.batch_verify([verification_id])
                    if not ok2 or not isinstance(batch_resp2, dict) or not batch_resp2.get("results"):
                        return False, {"error": "取消后重新提交失败", "raw": batch_resp2}
                    next_result = None
                    for it in (batch_resp2.get("results") or []):
                        if isinstance(it, dict) and it.get("verificationId") == verification_id:
                            next_result = it
                            break
                    if not next_result:
                        return False, {"error": "取消后重新提交未返回结果", "raw": batch_resp2}
                    current_step2 = str(next_result.get("currentStep") or "")
                    if current_step2 == "pending" and "checkToken" in next_result:
                        check_token = next_result.get("checkToken") or check_token
                        continue
                    if current_step2 == "success":
                        return True, next_result
                    return False, next_result

            return False, {"error": "验证超时（pending 状态持续过久）"}

        # 直接成功/失败
        elif current_step == "success":
            return True, first_result if isinstance(first_result, dict) else {"raw": first_result}
        else:
            return False, first_result if isinstance(first_result, dict) else {"raw": first_result}

    def verify_urls(
        self,
        sheerid_urls: list[str],
        *,
        max_batch_size: int = 5,
        max_retries: int = 160,
        poll_interval: float = 3.0,
    ) -> Tuple[bool, Dict]:
        """
        批量验证多个 SheerID URL：按 batch.1key.me 限制每次最多提交 5 个 verificationId，
        以减少 /api/batch 的计费次数。

        Returns:
            (是否全部成功, {"items": [{"url","verificationId","success","data"}...]})
        """

        def chunks(xs: list[str], n: int) -> list[list[str]]:
            out: list[list[str]] = []
            for i in range(0, len(xs), n):
                out.append(xs[i : i + n])
            return out

        def normalize_already_verified(item: dict) -> dict:
            if (
                item.get("currentStep") == "error"
                and isinstance(item.get("message"), str)
                and "Unexpected verification step: success" in item.get("message", "")
            ):
                normalized = dict(item)
                normalized["currentStep"] = "success"
                normalized["message"] = f"Already verified: {item.get('message')}"
                return normalized
            return item

        n = max(1, min(int(max_batch_size), 5))
        items: list[dict] = []
        batches: list[dict] = []
        total_cost: int = 0
        last_quota: Optional[int] = None

        # 先解析 verificationId
        url_by_vid: dict[str, str] = {}
        invalid_urls: list[str] = []
        for u in sheerid_urls:
            vid = self.extract_verification_id(u)
            if not vid:
                invalid_urls.append(u)
                continue
            url_by_vid[vid] = u

        for u in invalid_urls:
            items.append({"url": u, "verificationId": "", "success": False, "data": {"error": "无法提取 verificationId", "url": u}})

        vids = list(url_by_vid.keys())
        for batch_vids in chunks(vids, n):
            ok, batch_resp = self.batch_verify(batch_vids)
            meta: Dict[str, Any] = {}
            if isinstance(batch_resp, dict):
                meta = batch_resp.get("meta") or {}
                if not isinstance(meta, dict):
                    meta = {}
            try:
                if isinstance(meta, dict) and "cost" in meta:
                    total_cost += int(meta.get("cost"))  # type: ignore[arg-type]
            except Exception:
                pass
            try:
                if isinstance(meta, dict) and "current_quota" in meta:
                    last_quota = int(meta.get("current_quota"))  # type: ignore[arg-type]
            except Exception:
                pass
            batches.append({"verificationIds": list(batch_vids), "meta": meta, "success": bool(ok)})
            if not ok:
                for vid in batch_vids:
                    items.append(
                        {
                            "url": url_by_vid.get(vid, ""),
                            "verificationId": vid,
                            "success": False,
                            "data": batch_resp,
                        }
                    )
                continue

            raw_results = (batch_resp.get("results") or []) if isinstance(batch_resp, dict) else []
            first_by_vid: dict[str, dict] = {}
            if isinstance(raw_results, list):
                for it in raw_results:
                    if not isinstance(it, dict):
                        continue
                    vid = it.get("verificationId")
                    if not vid or vid not in batch_vids:
                        continue
                    if vid not in first_by_vid:
                        first_by_vid[vid] = it

            for vid in batch_vids:
                first = first_by_vid.get(vid)
                if not isinstance(first, dict):
                    items.append(
                        {
                            "url": url_by_vid.get(vid, ""),
                            "verificationId": vid,
                            "success": False,
                            "data": {"error": "未知响应格式", "raw": batch_resp},
                        }
                    )
                    continue

                first = normalize_already_verified(first)
                current_step = str(first.get("currentStep") or "")

                if current_step == "pending" and "checkToken" in first:
                    check_token = first.get("checkToken")
                    if not check_token:
                        items.append(
                            {
                                "url": url_by_vid.get(vid, ""),
                                "verificationId": vid,
                                "success": False,
                                "data": {"error": "pending 但未返回 checkToken", "raw": first},
                            }
                        )
                        continue

                    final_success = False
                    final_data: dict = {"error": "验证超时（pending 状态持续过久）"}
                    cancel_after = int(os.environ.get("SHEERID_PENDING_CANCEL_AFTER", "40"))
                    cancel_after = max(1, min(cancel_after, max_retries))
                    max_resubmit = int(os.environ.get("SHEERID_MAX_RESUBMIT", "2"))
                    max_resubmit = max(0, max_resubmit)
                    resubmit_count = 0
                    pending_count = 0
                    for retry in range(max_retries):
                        time.sleep(poll_interval)
                        done, status = self.check_status(check_token)
                        if isinstance(status, dict) and "checkToken" in status:
                            check_token = status.get("checkToken") or check_token
                        if done:
                            final_data = status if isinstance(status, dict) else {"raw": status}
                            final_success = bool(isinstance(status, dict) and status.get("currentStep") == "success")
                            break
                        pending_count += 1
                        self._status(f"vid={vid} pending 轮询 {retry + 1}/{max_retries}")
                        if pending_count >= cancel_after and resubmit_count < max_resubmit:
                            resubmit_count += 1
                            pending_count = 0
                            ok_cancel, cancel_resp = self.cancel_verification(vid)
                            self._status(f"vid={vid} pending 超时，已取消并准备重提 (ok={ok_cancel})")
                            self._log(f"cancel 响应: {cancel_resp}")
                            ok2, batch_resp2 = self.batch_verify([vid])
                            if not ok2 or not isinstance(batch_resp2, dict) or not batch_resp2.get("results"):
                                final_success = False
                                final_data = {"error": "取消后重新提交失败", "raw": batch_resp2}
                                break
                            next_result = None
                            for it in (batch_resp2.get("results") or []):
                                if isinstance(it, dict) and it.get("verificationId") == vid:
                                    next_result = it
                                    break
                            if not next_result:
                                final_success = False
                                final_data = {"error": "取消后重新提交未返回结果", "raw": batch_resp2}
                                break
                            current_step2 = str(next_result.get("currentStep") or "")
                            if current_step2 == "pending" and "checkToken" in next_result:
                                check_token = next_result.get("checkToken") or check_token
                                continue
                            final_data = next_result
                            final_success = current_step2 == "success"
                            break

                    items.append(
                        {
                            "url": url_by_vid.get(vid, ""),
                            "verificationId": vid,
                            "success": final_success,
                            "data": final_data,
                        }
                    )
                    continue

                if current_step == "success":
                    items.append({"url": url_by_vid.get(vid, ""), "verificationId": vid, "success": True, "data": first})
                else:
                    items.append({"url": url_by_vid.get(vid, ""), "verificationId": vid, "success": False, "data": first})

        all_ok = all(bool(it.get("success")) for it in items if it.get("verificationId") or it.get("url"))
        return all_ok, {"items": items, "batches": batches, "total_cost": total_cost, "last_quota": last_quota}
