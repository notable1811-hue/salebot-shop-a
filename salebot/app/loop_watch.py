"""Canh luồng chính (8/12): webhook có những quãng 8-60 giây không vào được → luồng chính bị chặn.

Một tác vụ asyncio cứ 0,5 giây đánh dấu "còn sống"; một luồng riêng kiểm tra dấu đó. Nếu quá BLOCK_SECONDS
không đánh dấu → ghi vào nhật ký đoạn code luồng chính đang chạy (để biết chỗ nào làm chặn), mỗi lần chặn ghi 1 lần.
Tìm trong nhật ký: "LUỒNG CHÍNH BỊ CHẶN".
"""
import asyncio
import logging
import sys
import threading
import time
import traceback

log = logging.getLogger(__name__)
TICK = 0.5
BLOCK_SECONDS = 2.0

_last = time.monotonic()


async def _tick() -> None:
    global _last
    while True:
        _last = time.monotonic()
        await asyncio.sleep(TICK)


def _watch(main_ident: int) -> None:
    reported = False
    started = 0.0
    while True:
        time.sleep(TICK)
        lag = time.monotonic() - _last
        if lag > BLOCK_SECONDS and not reported:
            reported, started = True, _last
            frame = sys._current_frames().get(main_ident)
            stack = "".join(traceback.format_stack(frame, limit=25)) if frame else "?"
            log.warning("LUỒNG CHÍNH BỊ CHẶN > %.0fs, đang chạy:\n%s", BLOCK_SECONDS, stack)
        elif lag <= BLOCK_SECONDS and reported:
            reported = False
            log.warning("LUỒNG CHÍNH hết chặn sau %.1fs", _last - started)


def start() -> None:
    """Gọi trong startup (đang ở luồng chính, có vòng lặp asyncio)."""
    asyncio.get_running_loop().create_task(_tick())
    threading.Thread(target=_watch, args=(threading.get_ident(),), daemon=True, name="loop-watch").start()
