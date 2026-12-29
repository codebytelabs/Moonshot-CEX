"""Optional Telegram alerts."""

from __future__ import annotations

from loguru import logger

from yolo.config import YoloConfig


def notify(cfg: YoloConfig, text: str) -> None:
    if not cfg.telegram_bot_token or not cfg.telegram_chat_id:
        logger.info(f"[yolo.alert] (no telegram) {text[:200]}")
        return
    url = f"https://api.telegram.org/bot{cfg.telegram_bot_token}/sendMessage"
    try:
        import httpx

        httpx.post(
            url,
            json={"chat_id": cfg.telegram_chat_id, "text": text[:3500]},
            timeout=20,
        )
    except Exception as e:
        logger.warning(f"[yolo.alert] telegram failed: {e}")
