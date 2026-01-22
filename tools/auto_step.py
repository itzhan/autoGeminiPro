from __future__ import annotations

import threading

_STEP_INPUT_LOCK = threading.Lock()
_STEP_MODE = False


def set_step_mode(enabled: bool) -> None:
    global _STEP_MODE
    _STEP_MODE = bool(enabled)


def is_step_mode() -> bool:
    return _STEP_MODE


def step_pause(msg: str) -> None:
    """
    单步调试：每个关键步骤都暂停，等待用户回车继续。

    开关：AUTO_STEP=1（或运行时提示输入 1）。
    注意：多线程下 input() 容易抢占 stdin，单步模式会在 main() 内强制并发=1 且顺序执行。
    """
    if not _STEP_MODE:
        return
    with _STEP_INPUT_LOCK:
        input(f"[单步] {msg}（按回车继续）：")
