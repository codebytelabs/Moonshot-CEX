# v9.13 Handoff — Multi-TF Confluence

## Shipped

| Knob | Value |
|------|-------|
| `CONFLUENCE_ENABLED` | true |
| `CONFLUENCE_ENFORCE` | true |
| `CONFLUENCE_MACRO_VETO` | true |
| `CONFLUENCE_FULL_MIN` | 75 |
| `CONFLUENCE_HALF_MIN` | 60 |
| `CONFLUENCE_SKIP_MIN` | 45 |
| `BREADTH_WEAK_TREAT_CHOPPY_PCT` | 10 |

## Log lines

- `[Swarm] … skipped: 4H macro veto` — STX-class block
- `[Swarm] … skipped: confluence` — low multi-TF score
- `[Swarm] … confluence half-size` — score 60–74
- `CHOPPY PAUSE` — breadth &lt; 15% (any regime)
- `[Confluence]` — shadow JSONL append

## Shadow validation

```bash
tail -f data/shadow_confluence.jsonl
grep Confluence logs/bot.log
```

## Rollback

```
CONFLUENCE_ENFORCE=false
CONFLUENCE_MACRO_VETO=false
BREADTH_WEAK_TREAT_CHOPPY_PCT=0
```

Keep `CONFLUENCE_MACRO_VETO=true` unless debugging — it's the STX fix.
