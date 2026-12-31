# rel_sector_compounders

Menu: - rel_sector_compounders(rows, top_n) [0pg]: Industry-beating compounders below industry PE

- **Track**: `long_term`
- **Rank Preset**: `long_term`
- **Recommended Page Size**: `50`
- **Description**: Beats industry on profit growth, ROE, ROCE while cheaper than industry PE

Hypothesis: Companies outgrowing and out-earning their own industry while trading below industry PE re-rate higher over 12M than absolute-ratio screens.
Target Blind Spot: Sector-level distortion where high-ROE/low-PE industries crowd out genuine leaders inside structurally higher-multiple sectors.
Kill Criterion: Retire if n >= 30 matured screener outcomes show mean_excess_pct <= 0.0% OR ic <= 0.0, or if the backing screener 904263 stops exporting required industry columns.

## Trendlyne Custom Screener Query (paste into Create New Screener)

Create URL: https://trendlyne.com/fundamentals/screener/create-screener/1/

```text
( Trendlyne Durability Score > 60 ) AND ( Net Profit Qtr Growth YoY % > Industry Net Profit Growth Qtr YoY % ) AND ( ROE Annual % > Industry Return on Equity ROE ) AND ( ROCE Annual % > Industry Return on Capital Employed ROCE ) AND ( PE TTM Price to Earnings < Industry PE TTM ) AND ( PE TTM Price to Earnings > 0 ) AND ( Piotroski Score >= 6 ) AND ( Total Debt to Total Equity Annual < 1 ) AND ( Promoter holding pledge percentage % Qtr < 5 ) AND ( Market Capitalization > 500 )
```

> Note: Set **Page Size: 50** before clicking **Export -> This Table** so exports are not truncated to 10 rows.

## Required CSV Columns

`Stock`, `NSE code`, `BSE code`, `ISIN`, `Sector`, `Industry`, `Current Price`, `Market Capitalization`, `Trendlyne Durability Score`, `Trendlyne Valuation Score`, `Trendlyne Momentum Score`, `PE TTM Price to Earnings`, `Industry PE TTM`, `ROE Annual %`, `Industry Return on Equity ROE`, `ROCE Annual %`, `Industry Return on Capital Employed ROCE`, `Net Profit Qtr Growth YoY %`, `Industry Net Profit Growth Qtr YoY %`, `Piotroski Score`, `Total Debt to Total Equity Annual`, `Promoter holding pledge percentage % Qtr`

## Recommended Numeric Filters

```json
{
  "min_dvm_durability": 60,
  "min_market_cap": 500,
  "min_roe": 12
}
```

## Promotion Command (After Review)

```powershell
python tool_promoter.py --promote rel_sector_compounders
```
