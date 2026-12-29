# MoonShotCEX-YOLO

Binance-only autonomous book: **Spot listed + Alpha curated** → gate → score → StrongBuy/Sell mind → manage holdings.

## Live (VM5)

- Service: `moonshot-yolo.service` (`YOLO_LIVE=1`, `YOLO_ALPHA=1`)
- UI: `http://<vm>:8888/yolo`
- API: `/api/yolo/status` · `/portfolio` · `/universe` · `/orders` · `POST /run`

**Alpha-only** (no Spot twin): discovered + ranked; fills need Binance Alpha UI (or optional `BINANCE_WEB_COOKIE` + `YOLO_ALPHA_ONLY_LIVE=1`). Names with Spot listing / `cexCoinName` auto-trade via Spot API.

## Tests

```bash
pytest tests/test_yolo_engine.py tests/test_yolo_pm.py tests/test_yolo_alpha.py -q
```
