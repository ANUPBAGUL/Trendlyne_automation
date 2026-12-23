# lt_bfsi_quality

Menu: - lt_bfsi_quality(rows, top_n) [0pg]: Filter & rank quality BFSI compounders

- **Track**: `long_term`
- **Rank Preset**: `long_term`
- **Recommended Page Size**: `50`
- **Description**: High-quality banks & NBFCs using BFSI-specific NPA, NIM, CAR metrics

## Trendlyne Custom Screener Query (paste into Create New Screener)

Create URL: https://trendlyne.com/fundamentals/screener/create-screener/1/

```text
( Trendlyne Durability Score > 55 ) AND ( ROE Annual % > 12 ) AND ( RoA Annual % > 1.0 ) AND ( NIM Annual % > 2.5 ) AND ( Gross NPA ratio Qtr % > 0 ) AND ( Gross NPA ratio Qtr % < 4 ) AND ( Net NPA ratio % Qtr > 0 ) AND ( Net NPA ratio % Qtr < 1.5 ) AND ( Market Capitalization > 1000 )
```

> Note: Set **Page Size: 50** before clicking **Export -> This Table** so exports are not truncated to 10 rows.

## Required CSV Columns

`Stock`, `NSE code`, `BSE code`, `ISIN`, `Sector`, `Industry`, `Current Price`, `Market Capitalization`, `Trendlyne Durability Score`, `Trendlyne Valuation Score`, `Trendlyne Momentum Score`, `ROE Annual %`, `RoA Annual %`, `NIM Annual %`, `CASA Ratio Annual %`, `Gross NPA ratio Qtr %`, `Net NPA ratio % Qtr`, `Capital Adequacy Ratio Qtr %`, `Price to Book Value`, `Sector PE TTM`, `Industry PE TTM`, `SWOT Strengths`, `TL Checklist Positive Score`, `Insider & SAST Buys as %Total Shares Last Month`, `MF holding change 1Month %`, `Is Stock In PBV Buy Zone`

## Recommended Numeric Filters

```json
{
  "min_dvm_durability": 55,
  "min_market_cap": 1000,
  "min_roe": 12
}
```

## Promotion Command (After Review)

```powershell
python tool_promoter.py --promote lt_bfsi_quality
```
