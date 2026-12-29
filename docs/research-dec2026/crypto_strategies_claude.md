I'll pull what traders report on Reddit, X and elsewhere, then check those claims against harder evidence.

The best-supported strategy I found is **slow trend-following on spot Bitcoin**, mainly because it cuts crash losses. Nothing here is "highly likely" to make money.

I also couldn't find Reddit or X success reviews I'd trust as proof. My searches mostly returned vendor pages, blogs and short samples, so I ranked on harder data and backtested the top three myself.

| # | Strategy | What to expect | My confidence |
|---|---|---|---|
| 1 | 200-day trend filter | Catches big trends, sits out much of crashes | Highest |
| 2 | Breakout ensemble, volatility-sized | Lower return, much smaller drawdowns | High for risk control |
| 3 | Tilted weekly DCA (dollar-cost averaging) | Small edge over plain DCA | Medium |
| 4 | Stablecoin lending | About 3.5–5% | Medium, with tail risk |
| 5 | NostalgiaForInfinity (Freqtrade bot) | Unproven | Paper trade only |
| 6 | Funding-rate carry | Thin right now | Wait |

**My backtest to 27 Dec 2026** (yearly return / worst drop; 0.2% costs, idle cash earns nothing)

| Strategy | Since 2015 | Since 2022 | Last 12 months |
|---|---|---|---|
| Buy and hold | 52% / -84% | 1% / -67% | -44% / -56% |
| 200-day filter | 56% / -68% | 23% / -32% | 3% / -18% |
| Ensemble | 23% / -21% | 7% / -15% | -3% / -6% |

**Today:** BTC closed at $49,251 against a 200-day average of $68,322. Rule 1 says cash, and rule 2 says 10% BTC.

**The catch:** starting in 2022 flatters trend rules, because it begins with a crash. In 2021 the 200-day rule lost 18% while holding made 60%.

## Logic

**1. 200-day filter.** Check once a day and trade the next day. Lengths from 100 to 300 days all beat holding since 2022.

```python
weight = (px > px.rolling(200).mean()).shift(1)  # 1 = BTC, 0 = cash
```

**2. Ensemble**

```
for n in [5,10,20,30,60,90,150,250,360] days:
    enter on a new n-day high
    exit below the channel midpoint (stop only moves up)
weight = share of systems long × min(1, 25% / volatility)
```

An [independent test](https://github.com/creditcomebackclub/crypto-trend-research) of a similar idea found 28% a year with a 34% worst drop, against 44% and 77% for holding. Expect protection rather than outperformance.

**3. Tilted DCA.** Buy weekly: double below the 200-day average, half above 1.5 times it. From 2018, each dollar became $3.30 versus $2.98 for plain DCA. From 2025 it's still underwater at $0.62. This is a long-term bucket, separate from the trend money.

**4. Stablecoins.** On 23 December, Aave paid 3.54% on USDC and Ethena's sUSDe 5.06%. You take contract and depeg risk for that.

**5. NostalgiaForInfinity.** In a [public paper test](https://github.com/intoApex/freqtrade-strategies-results), version X8 turned $1,000 into $1,053 over 44 days, on only 9 trades. Run it with `dry_run: true` for at least three months.

**6. Funding carry.** Buy spot and short the same amount of perpetual futures. After fees it made 38% of position size in 2021 but 2.42% in the year to November 2026. From Singapore, access is also a problem: licensed providers can't offer retail leveraged crypto, and MAS has put Bybit and Hyperliquid on its Investor Alert List.

## Skip these

- **Grid bots:** a 58-month test averaged -0.39% a month against +2.03% for holding.
- **Copy trading:** in one 90-day study, only 48% of followers profited, versus 97% of lead traders.
- **Altcoin momentum rotation:** the independent test above saw a 98.7% drawdown.
- **LLM trading agents:** in Alpha Arena's first season, four of six models lost money.
- **Polymarket bots:** the site is blocked in Singapore under the Gambling Control Act.

**Next step:** run `crypto_strategies.py` and paper trade rules 1 and 2 for a month. Its `--funding` check is untested, since I couldn't reach the exchange from here. This is research, not financial advice.

docs/research-dec2026/crypto_strategies.py