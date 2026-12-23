# lt_compounders

Menu: - lt_compounders(rows, top_n) [0pg]: Filter & rank long-term quality compounders

- **Track**: `long_term`
- **Rank Preset**: `long_term`
- **Recommended Page Size**: `50`
- **Description**: High-ROE, low-debt quality compounders with earnings quality checks

## Trendlyne Custom Screener Query (paste into Create New Screener)

Create URL: https://trendlyne.com/fundamentals/screener/create-screener/1/

```text
( Trendlyne Durability Score > 65 ) AND ( Trendlyne Valuation Score > 45 ) AND ( ROE Annual % > 15 ) AND ( ROCE Annual % > 15 ) AND ( Total Debt to Total Equity Annual < 0.8 ) AND ( Revenue Growth Annual YoY % > 5 ) AND ( Net Profit Annual YoY Growth % > 5 ) AND ( Piotroski Score >= 6 ) AND ( Sloan Ratio >= -10 ) AND ( Sloan Ratio <= 10 ) AND ( Altman Zscore > 2.5 ) AND ( Promoter holding pledge percentage % Qtr < 5 ) AND ( Market Capitalization > 500 )
```

> Note: Set **Page Size: 50** before clicking **Export -> This Table** so exports are not truncated to 10 rows.

## Required CSV Columns

`Stock`, `NSE code`, `BSE code`, `ISIN`, `Sector`, `Industry`, `Current Price`, `Market Capitalization`, `Trendlyne Durability Score`, `Trendlyne Valuation Score`, `Trendlyne Momentum Score`, `PE TTM Price to Earnings`, `Price to Book Value`, `ROE Annual %`, `ROCE Annual %`, `Total Debt to Total Equity Annual`, `Revenue Growth Annual YoY %`, `Net Profit Annual YoY Growth %`, `Piotroski Score`, `Sloan Ratio`, `Altman Zscore`, `Promoter holding pledge percentage % Qtr`, `GSM stage`, `ASM Long term stage`, `Sector PE TTM`, `Industry PE TTM`, `SWOT Strengths`, `TL Checklist Positive Score`, `Insider & SAST Buys as %Total Shares Last Month`, `MF holding change 1Month %`, `Is Stock In PE Buy Zone`, `Is Stock In PBV Buy Zone`

## Recommended Numeric Filters

```json
{
  "min_dvm_durability": 65,
  "min_valuation_score": 45,
  "max_pe": 40,
  "min_market_cap": 500,
  "min_roe": 15
}
```

## Promotion Command (After Review)

```powershell
python tool_promoter.py --promote lt_compounders
```
