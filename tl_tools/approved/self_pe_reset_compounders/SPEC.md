# self_pe_reset_compounders

Menu: - self_pe_reset_compounders(rows, top_n) [0pg]: ROE/OCF compounders below 3Y/5Y/10Y avg PE

- **Track**: `long_term`
- **Rank Preset**: `long_term`
- **Recommended Page Size**: `50`
- **Description**: Quality compounders trading below own 3Y, 5Y & 10Y avg PE with OCF growth

Hypothesis: High-ROE, cash-generating compounders trading below their own 3Y/5Y/10Y median valuation deliver asymmetric 12M mean-reversion upside net of LTCG.
Target Blind Spot: Absolute low-PE filters that miss quality franchises temporarily de-rated relative to their own history.
Kill Criterion: Retire if n >= 30 matured screener outcomes show mean_excess_pct <= 0.0% OR ic <= 0.0, or if the backing screener 904265 stops exporting PE 3Y/5Y/10Y average columns.

## Trendlyne Custom Screener Query (paste into Create New Screener)

Create URL: https://trendlyne.com/fundamentals/screener/create-screener/1/

```text
( PE TTM Price to Earnings > 0 ) AND ( PE TTM Price to Earnings < PE 3Yr Average ) AND ( PE TTM Price to Earnings < PE 5Yr Average ) AND ( PE TTM Price to Earnings < PE 10Yr Average ) AND ( ROE Annual % > 15 ) AND ( Operating Cash Flow YoY Growth % > 0 ) AND ( Trendlyne Durability Score > 60 ) AND ( Promoter holding pledge percentage % Qtr < 5 ) AND ( Market Capitalization > 500 )
```

> Note: Set **Page Size: 50** before clicking **Export -> This Table** so exports are not truncated to 10 rows.

## Required CSV Columns

`Stock`, `NSE code`, `BSE code`, `ISIN`, `Sector`, `Industry`, `Current Price`, `Market Capitalization`, `Trendlyne Durability Score`, `Trendlyne Valuation Score`, `Trendlyne Momentum Score`, `PE TTM Price to Earnings`, `PE 3Yr Average`, `PE 5Yr Average`, `PE 10Yr Average`, `ROE Annual %`, `Operating Cash Flow YoY Growth %`, `Promoter holding pledge percentage % Qtr`, `Is Stock in PE Sell Zone`

## Recommended Numeric Filters

```json
{
  "min_dvm_durability": 60,
  "min_market_cap": 500,
  "min_roe": 15
}
```

## Promotion Command (After Review)

```powershell
python tool_promoter.py --promote self_pe_reset_compounders
```
