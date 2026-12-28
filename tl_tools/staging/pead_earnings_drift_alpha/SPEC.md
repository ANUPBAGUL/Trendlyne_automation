# pead_earnings_drift_alpha

Menu: - pead_earnings_drift_alpha(rows, top_n) [0pg]: YoY Profit Acceleration with Momentum

- **Track**: `swing`
- **Rank Preset**: `momentum`
- **Recommended Page Size**: `50`
- **Description**: Identify stocks with high YoY earnings growth and positive momentum to capture post-earnings drift.

## Trendlyne Custom Screener Query (paste into Create New Screener)

Create URL: https://trendlyne.com/fundamentals/screener/create-screener/1/

```text
( Net Profit Qtr Growth YoY % > 20 ) AND ( EPS Qtr YoY Growth % > 20 ) AND ( Operating Profit Qtr Margin% YoY Change > 0 ) AND ( Trendlyne Momentum Score > 60 )
```

> Note: Set **Page Size: 50** before clicking **Export -> This Table** so exports are not truncated to 10 rows.

## Required CSV Columns

`Stock`, `NSE code`, `BSE code`, `ISIN`, `Sector`, `Market Capitalization`, `Net Profit Qtr Growth YoY %`, `Operating Profit Qtr Margin% YoY Change`, `Trendlyne Momentum Score`, `Day volume multiple of week`, `Current Price`

## Recommended Numeric Filters

```json
{
  "min_market_cap": 1000,
  "min_volume_shock": 1.5
}
```

## Promotion Command (After Review)

```powershell
python tool_promoter.py --promote pead_earnings_drift_alpha
```
