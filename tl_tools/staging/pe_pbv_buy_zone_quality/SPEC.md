# pe_pbv_buy_zone_quality

Menu: - pe_pbv_buy_zone_quality(rows, top_n) [0pg]: Screen quality stocks in PE/PBV buy zones

- **Track**: `long_term`
- **Rank Preset**: `value`
- **Recommended Page Size**: `50`
- **Description**: High-durability compounders trading inside historical PE or PBV buy zones

## Trendlyne Custom Screener Query (paste into Create New Screener)

Create URL: https://trendlyne.com/fundamentals/screener/create-screener/1/

```text
( Trendlyne Durability Score > 60 ) AND ( Trendlyne Valuation Score > 55 ) AND ( ROE Annual % > 14 ) AND ( Revenue Growth Annual YoY % > 5 ) AND ( Net Profit Annual YoY Growth % > 5 ) AND ( Market Capitalization > 500 ) AND ( ( Is Stock In PE Buy Zone = 1 ) OR ( Is Stock In PBV Buy Zone = 1 ) )
```

> Note: Set **Page Size: 50** before clicking **Export -> This Table** so exports are not truncated to 10 rows.

## Required CSV Columns

`Stock`, `NSE code`, `BSE code`, `ISIN`, `Sector`, `Current Price`, `Market Capitalization`, `Trendlyne Durability Score`, `Trendlyne Valuation Score`, `Trendlyne Momentum Score`, `PE TTM Price to Earnings`, `PE 3Yr Average`, `PE 5Yr Average`, `Is Stock In PE Buy Zone`, `Is Stock In PBV Buy Zone`, `ROE Annual %`, `Revenue Growth Annual YoY %`, `Net Profit Annual YoY Growth %`

## Recommended Numeric Filters

```json
{
  "min_dvm_durability": 60,
  "min_valuation_score": 55,
  "min_market_cap": 500,
  "min_roe": 14
}
```

## Promotion Command (After Review)

```powershell
python tool_promoter.py --promote pe_pbv_buy_zone_quality
```
