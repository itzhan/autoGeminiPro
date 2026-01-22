from __future__ import annotations

import os
import time
import traceback
from typing import Any, Callable, Optional, Tuple, Type

from auto_step import is_step_mode, step_pause


def retry(
    step: str,
    fn: Callable[[], Any],
    *,
    max_attempts: int,
    base_delay_s: float,
    backoff: float,
    retry_exceptions: Tuple[Type[BaseException], ...] = (Exception,),
) -> Any:
    last_exc: Optional[BaseException] = None
    for attempt in range(1, max_attempts + 1):
        try:
            return fn()
        except retry_exceptions as exc:  # noqa: PERF203
            last_exc = exc
            print(f"[重试] {step}（{attempt}/{max_attempts}）err={exc}")
            if os.environ.get("AUTO_DEBUG", "").strip() == "1":
                traceback.print_exc()
            if is_step_mode():
                step_pause(f"{step} 失败：{exc}")
            if attempt >= max_attempts:
                break
            time.sleep(base_delay_s * (backoff ** (attempt - 1)))
    raise RuntimeError(f"步骤多次重试仍失败：{step}") from last_exc
