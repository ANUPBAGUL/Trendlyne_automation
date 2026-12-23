# smart_money_accumulation

Menu: - smart_money_accumulation(rows, top_n) [0pg]: Filter & rank MF/FII accumulation ideas

- **Track**: `long_term`
- **Rank Preset**: `quality`
- **Recommended Page Size**: `50`
- **Description**: Durable stocks with rising MF/FII holdings and YoY earnings growth

## Trendlyne Custom Screener Query (paste into Create New Screener)

Create URL: https://trendlyne.com/fundamentals/screener/create-screener/1/

```text
( Trendlyne Durability Score > 55 ) AND ( MF holding change 3Month% > 0.2 ) AND ( FII holding change QoQ % > 0 ) AND ( Promoter holding pledge percentage % Qtr < 5 ) AND ( Revenue Growth Qtr YoY % > 0 ) AND ( Net Profit Qtr Growth YoY % > 0 ) AND ( Market Capitalization > 500 )
```

> Note: Set **Page Size: 50** before clicking **Export -> This Table** so exports are not truncated to 10 rows.

## Required CSV Columns

`Stock`, `NSE code`, `BSE code`, `ISIN`, `Sector`, `Current Price`, `Market Capitalization`, `Trendlyne Durability Score`, `Trendlyne Valuation Score`, `Trendlyne Momentum Score`, `MF holding current Qtr %`, `MF holding change 1Month %`, `MF holding change 3Month%`, `FII holding change QoQ %`, `Promoter holding change QoQ %`, `Promoter holding pledge percentage % Qtr`, `Insider & SAST Buys as %Total Shares Last Month`, `Revenue Growth Qtr YoY %`, `Net Profit Qtr Growth YoY %`, `Sector PE TTM`, `Industry PE TTM`, `SWOT Strengths`, `TL Checklist Positive Score`, `Is Stock In PE Buy Zone`

## Recommended Numeric Filters

```json
{
  "min_dvm_durability": 55,
  "min_market_cap": 500
}
```

## Promotion Command (After Review)

```powershell
python tool_promoter.py --promote smart_money_accumulation
```
