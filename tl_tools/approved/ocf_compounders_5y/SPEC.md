# ocf_compounders_5y

Menu: - ocf_compounders_5y(rows, top_n) [0pg]: 5Y positive OCF compounders with dividend yield

- **Track**: `long_term`
- **Rank Preset**: `long_term`
- **Recommended Page Size**: `50`
- **Description**: 5 consecutive years positive operating cash flow with 3Y OCF growth & dividend

Hypothesis: Businesses converting earnings to rising operating cash flow with modest dividend discipline outperform Nifty 500 on a 12M LTCG basis with lower drawdowns.
Target Blind Spot: Earnings-quality and cash-conversion blind spot across non-BFSI compounders and value screens.
Kill Criterion: Retire if n >= 30 matured outcomes show mean_excess_pct <= 0.0% OR ic <= 0.0, or if 0 non-circular runs occur in 60 days.

## Trendlyne Custom Screener Query (paste into Create New Screener)

Create URL: https://trendlyne.com/fundamentals/screener/create-screener/1/

```text
( Cash from Operating Activity Annual > 0 ) AND ( Cash from Operating Activity Annual 1Yr Ago > 0 ) AND ( Cash from Operating Activity Annual 2Yr Ago > 0 ) AND ( Cash from Operating Activity Annual 3Yr Ago > 0 ) AND ( Cash from Operating Activity Annual 4Yr Ago > 0 ) AND ( Operating Cash Flow 3Yr Growth % > 10 ) AND ( Dividend yield 1yr % > 0.5 ) AND ( Trendlyne Durability Score > 60 ) AND ( Promoter holding pledge percentage % Qtr < 5 ) AND ( Market Capitalization > 500 )
```

> Note: Set **Page Size: 50** before clicking **Export -> This Table** so exports are not truncated to 10 rows.

## Required CSV Columns

`Stock`, `NSE code`, `BSE code`, `ISIN`, `Sector`, `Industry`, `Current Price`, `Market Capitalization`, `Trendlyne Durability Score`, `Trendlyne Valuation Score`, `Trendlyne Momentum Score`, `Cash from Operating Activity Annual`, `Operating Cash Flow 3Yr Growth %`, `Dividend yield 1yr %`, `ROE Annual %`, `Promoter holding pledge percentage % Qtr`, `Is Stock in PE Sell Zone`

## Recommended Numeric Filters

```json
{
  "min_dvm_durability": 60,
  "min_market_cap": 500
}
```

## Promotion Command (After Review)

```powershell
python tool_promoter.py --promote ocf_compounders_5y
```
