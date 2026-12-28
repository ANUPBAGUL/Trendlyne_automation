# debt_reduction_rerating

Menu: - debt_reduction_rerating(rows, top_n) [0pg]: Deleveraging turnarounds with ICR > 3x

- **Track**: `long_term`
- **Rank Preset**: `quality`
- **Recommended Page Size**: `50`
- **Description**: Falling long-term D/E YoY with healthy ICR (>3x) and earnings growth

## Trendlyne Custom Screener Query (paste into Create New Screener)

Create URL: https://trendlyne.com/fundamentals/screener/create-screener/1/

```text
( Long Term Debt To Equity Annual < Long Term Debt To Equity Annual 1Yr Ago ) AND ( Interest Coverage Ratio Annual > 3 ) AND ( Net Profit Annual YoY Growth % > 10 ) AND ( Trendlyne Durability Score > 55 ) AND ( Market Capitalization > 500 )
```

> Note: Set **Page Size: 50** before clicking **Export -> This Table** so exports are not truncated to 10 rows.

## Required CSV Columns

`Stock`, `NSE code`, `BSE code`, `ISIN`, `Sector`, `Industry`, `Current Price`, `Market Capitalization`, `Trendlyne Durability Score`, `Trendlyne Valuation Score`, `Trendlyne Momentum Score`, `Long Term Debt To Equity Annual`, `Long Term Debt To Equity Annual 1Yr Ago`, `Interest Coverage Ratio Annual`, `Net Profit Annual YoY Growth %`, `ROE Annual %`, `Is Stock in PE Sell Zone`

## Recommended Numeric Filters

```json
{
  "min_dvm_durability": 55,
  "min_market_cap": 500
}
```

## Promotion Command (After Review)

```powershell
python tool_promoter.py --promote debt_reduction_rerating
```
