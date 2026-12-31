# cashflow_margin_expanders

Menu: - cashflow_margin_expanders(rows, top_n) [0pg]: Screen OCF compounders with rising margins

- **Track**: `long_term`
- **Rank Preset**: `long_term`
- **Recommended Page Size**: `50`
- **Description**: Operating cash-flow compounders with YoY operating margin expansion

## Trendlyne Custom Screener Query (paste into Create New Screener)

Create URL: https://trendlyne.com/fundamentals/screener/create-screener/1/

```text
( Trendlyne Durability Score > 60 ) AND ( Operating Cash Flow 3Yr Growth % > 10 ) AND ( Operating Profit Qtr Margin% YoY Change > 0.5 ) AND ( Revenue Growth Qtr YoY % > 5 ) AND ( Total Debt to Total Equity Annual < 0.8 ) AND ( Market Capitalization > 500 )
```

> Note: Set **Page Size: 50** before clicking **Export -> This Table** so exports are not truncated to 10 rows.

## Required CSV Columns

`Stock`, `NSE code`, `BSE code`, `ISIN`, `Sector`, `Current Price`, `Market Capitalization`, `Trendlyne Durability Score`, `Trendlyne Valuation Score`, `Trendlyne Momentum Score`, `Cash from Operating Activity Annual`, `Operating Cash Flow 3Yr Growth %`, `Operting Profit Margin Annual %`, `Operating Profit Qtr Margin% YoY Change`, `Revenue Growth Qtr YoY %`, `Total Debt to Total Equity Annual`

## Recommended Numeric Filters

```json
{
  "min_dvm_durability": 60,
  "min_market_cap": 500
}
```

## Promotion Command (After Review)

```powershell
python tool_promoter.py --promote cashflow_margin_expanders
```
