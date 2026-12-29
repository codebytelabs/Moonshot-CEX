"""CoinGecko free-tier ingest."""

from __future__ import annotations

from typing import Any

from yolo.clients import HttpClient
from yolo.config import YoloConfig
from yolo.models import Candidate


class CoinGeckoClient:
    def __init__(self, cfg: YoloConfig, http: HttpClient | None = None) -> None:
        self.cfg = cfg
        self.http = http or HttpClient(cfg.http_timeout)

    def trending(self) -> list[Candidate]:
        data = self.http.get_json(f"{self.cfg.coingecko_base}/search/trending")
        out: list[Candidate] = []
        for i, item in enumerate(data.get("coins") or []):
            c = item.get("item") or {}
            out.append(
                Candidate(
                    coin_id=c.get("id") or "",
                    symbol=(c.get("symbol") or "").upper(),
                    name=c.get("name") or "",
                    market_cap=float(c.get("market_cap") or 0),
                    price=float((c.get("data") or {}).get("price") or 0),
                    source="coingecko_trending",
                    trending_rank=i + 1,
                    extra={"score": c.get("score"), "slug": c.get("slug")},
                )
            )
        return [c for c in out if c.coin_id]

    def markets(self, vs: str = "usd", per_page: int = 100, page: int = 1) -> list[Candidate]:
        data = self.http.get_json(
            f"{self.cfg.coingecko_base}/coins/markets",
            params={
                "vs_currency": vs,
                "order": "volume_desc",
                "per_page": per_page,
                "page": page,
                "sparkline": "false",
                "price_change_percentage": "24h,7d",
            },
        )
        return self._parse_markets(data)

    def markets_by_ids(self, ids: list[str], vs: str = "usd") -> list[Candidate]:
        if not ids:
            return []
        data = self.http.get_json(
            f"{self.cfg.coingecko_base}/coins/markets",
            params={
                "vs_currency": vs,
                "ids": ",".join(ids),
                "sparkline": "false",
                "price_change_percentage": "24h,7d",
            },
        )
        return self._parse_markets(data)

    def _parse_markets(self, data: list | None) -> list[Candidate]:
        out: list[Candidate] = []
        for row in data or []:
            out.append(
                Candidate(
                    coin_id=row.get("id") or "",
                    symbol=(row.get("symbol") or "").upper(),
                    name=row.get("name") or "",
                    market_cap=float(row.get("market_cap") or 0),
                    volume_24h=float(row.get("total_volume") or 0),
                    price=float(row.get("current_price") or 0),
                    price_change_24h=float(row.get("price_change_percentage_24h") or 0),
                    price_change_7d=float(row.get("price_change_percentage_7d_in_currency") or 0),
                    source="coingecko_markets",
                    category=_guess_category(row.get("id") or "", row.get("name") or ""),
                )
            )
        return [c for c in out if c.coin_id]

    def coin_detail(self, coin_id: str) -> dict[str, Any]:
        return self.http.get_json(
            f"{self.cfg.coingecko_base}/coins/{coin_id}",
            params={
                "localization": "false",
                "tickers": "false",
                "market_data": "true",
                "community_data": "true",
                "developer_data": "true",
            },
        )

    def enrich(self, c: Candidate) -> Candidate:
        try:
            d = self.coin_detail(c.coin_id)
        except Exception:
            return c
        if not isinstance(d, dict):
            return c
        platforms = {k: v for k, v in (d.get("platforms") or {}).items() if v}
        c.platforms = platforms
        cats = d.get("categories") or []
        if cats:
            c.category = _normalize_category(cats[0])
        md = d.get("market_data") or {}
        mcap = md.get("market_cap") if isinstance(md.get("market_cap"), dict) else {}
        vol = md.get("total_volume") if isinstance(md.get("total_volume"), dict) else {}
        price = md.get("current_price") if isinstance(md.get("current_price"), dict) else {}
        c.market_cap = float((mcap or {}).get("usd") or c.market_cap or 0)
        c.volume_24h = float((vol or {}).get("usd") or c.volume_24h or 0)
        c.price = float((price or {}).get("usd") or c.price or 0)
        c.price_change_24h = float(md.get("price_change_percentage_24h") or c.price_change_24h or 0)
        c.price_change_7d = float(md.get("price_change_percentage_7d") or c.price_change_7d or 0)
        c.extra["community"] = d.get("community_data") or {}
        c.extra["developer"] = d.get("developer_data") or {}
        c.extra["categories"] = cats
        c.extra["genesis_date"] = d.get("genesis_date")
        return c


def _normalize_category(raw: str) -> str:
    s = raw.lower().replace(" ", "-")
    aliases = {
        "artificial-intelligence-(ai)": "artificial-intelligence",
        "meme": "meme-token",
        "memes": "meme-token",
        "real-world-assets-(rwa)": "real-world-assets-rwa",
    }
    return aliases.get(s, s)


def _guess_category(coin_id: str, name: str) -> str:
    blob = f"{coin_id} {name}".lower()
    if any(x in blob for x in ("ai", "artificial", "neural", "gpt")):
        return "artificial-intelligence"
    if "meme" in blob or "pepe" in blob or "doge" in blob:
        return "meme-token"
    if "rwa" in blob:
        return "real-world-assets-rwa"
    return "unknown"
