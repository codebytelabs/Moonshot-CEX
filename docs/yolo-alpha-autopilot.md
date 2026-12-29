# Alpha Autopilot (session fills)

Official Binance Alpha REST API = **market data only**. Retail Alpha buys need a
logged-in **web session**. VIP Liquidity Provider APIs exist but require Spot VIP3
/ ~$3M monthly Alpha volume.

## One-time setup (enables Alpha auto-buy)

1. On your laptop, log into https://www.binance.com
2. DevTools → Network → open Alpha page → pick any `bapi/.../private/...` request
3. Copy the full `Cookie` header
4. On VM5:

```bash
ssh root@YOUR_VM
cd /root/moonshot-cex
./scripts/yolo_alpha_session.sh
# paste cookie when prompted
systemctl restart moonshot-yolo
curl -s http://127.0.0.1:8080/api/yolo/alpha/session
```

Expect `"autopilot_armed": true`.

Cookie file: `data/yolo/alpha_session.env` (mode 600). Refresh when Binance logs you out
(usually days–weeks). Never commit this file.

## Behavior once armed

- YOLO scores Spot + Alpha every 4h
- Alpha-only StrongBuy/Buy fills via session MARKET orders
- Caps: max 4 new Alpha buys / cycle, ≤35% book in Alpha sleeve
- Spot twins still use normal API keys

## Status

`GET /api/yolo/alpha/session` · Overwatch / YOLO OPS shows Alpha autopilot badge
