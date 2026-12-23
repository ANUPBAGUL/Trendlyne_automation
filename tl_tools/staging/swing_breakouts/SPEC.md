# swing_breakouts

Menu: - swing_breakouts(rows, top_n) [0pg]: Filter & rank high-RS swing breakouts

- **Track**: `swing`
- **Rank Preset**: `swing`
- **Recommended Page Size**: `50`
- **Description**: Momentum swing breakouts above 50/200 DMA with delivery & RS surge

## Trendlyne Custom Screener Query (paste into Create New Screener)

Create URL: https://trendlyne.com/fundamentals/screener/create-screener/1/

```text
( Trendlyne Momentum Score > 60 ) AND ( Trendlyne Durability Score > 55 ) AND ( % LTP Above 50D SMA > 0 ) AND ( % LTP Above 200D SMA > 0 ) AND ( Day volume multiple of week > 1.5 ) AND ( Relative returns vs Nifty500 month% > 0 ) AND ( Delivery% volume end of day > 35 ) AND ( Market Capitalization > 300 )
```

> Note: Set **Page Size: 50** before clicking **Export -> This Table** so exports are not truncated to 10 rows.

## Required CSV Columns

`Stock`, `NSE code`, `BSE code`, `ISIN`, `Sector`, `Current Price`, `Market Capitalization`, `Trendlyne Durability Score`, `Trendlyne Valuation Score`, `Trendlyne Momentum Score`, `% LTP Above 50D SMA`, `% LTP Above 200D SMA`, `Day RSI`, `Day MACD`, `Day volume multiple of week`, `Delivery% volume end of day`, `Relative returns vs Nifty500 month%`, `Discount to 52Week High %`, `GSM stage`, `Sector PE TTM`, `Industry PE TTM`, `SWOT Strengths`, `TL Checklist Positive Score`, `Insider & SAST Buys as %Total Shares Last Month`, `MF holding change 1Month %`

## Recommended Numeric Filters

```json
{
  "min_dvm_durability": 55,
  "min_market_cap": 300,
  "max_pe": 60
}
```

## Promotion Command (After Review)

```powershell
python tool_promoter.py --promote swing_breakouts
```
