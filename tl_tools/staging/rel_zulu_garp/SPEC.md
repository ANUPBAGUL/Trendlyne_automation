# rel_zulu_garp

Menu: - rel_zulu_garp(rows, top_n) [0pg]: Relative GARP stocks with PEG below industry

- **Track**: `long_term`
- **Rank Preset**: `quality`
- **Recommended Page Size**: `50`
- **Description**: Zulu Principle GARP: beats sector rev/PAT growth with PEG below industry

## Trendlyne Custom Screener Query (paste into Create New Screener)

Create URL: https://trendlyne.com/fundamentals/screener/create-screener/1/

```text
( Trendlyne Durability Score > 60 ) AND ( Revenue Growth Qtr YoY % > Sector Revenue Growth Qtr YoY % ) AND ( Net Profit Qtr Growth YoY % > Sector Net Profit Growth Qtr YoY % ) AND ( PEG TTM PE to Growth > 0 ) AND ( PEG TTM PE to Growth < 1.5 ) AND ( PEG TTM PE to Growth < Industry PEG TTM ) AND ( ROE Annual % > 14 ) AND ( Promoter holding pledge percentage % Qtr < 5 ) AND ( Market Capitalization > 500 )
```

> Note: Set **Page Size: 50** before clicking **Export -> This Table** so exports are not truncated to 10 rows.

## Required CSV Columns

`Stock`, `NSE code`, `BSE code`, `ISIN`, `Sector`, `Industry`, `Current Price`, `Market Capitalization`, `Trendlyne Durability Score`, `Trendlyne Valuation Score`, `Trendlyne Momentum Score`, `PEG TTM PE to Growth`, `Industry PEG TTM`, `Revenue Growth Qtr YoY %`, `Sector Revenue Growth Qtr YoY %`, `Net Profit Qtr Growth YoY %`, `Sector Net Profit Growth Qtr YoY %`, `ROE Annual %`, `Promoter holding pledge percentage % Qtr`

## Recommended Numeric Filters

```json
{
  "min_dvm_durability": 60,
  "min_market_cap": 500,
  "min_roe": 14
}
```

## Promotion Command (After Review)

```powershell
python tool_promoter.py --promote rel_zulu_garp
```
