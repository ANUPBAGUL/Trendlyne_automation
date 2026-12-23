# rel_momentum_leaders

Menu: - rel_momentum_leaders(rows, top_n) [0pg]: Industry/sector RS momentum swing leaders

- **Track**: `swing`
- **Rank Preset**: `swing`
- **Recommended Page Size**: `50`
- **Description**: Outperforms industry & sector 1M with rising momentum score and profit growth

## Trendlyne Custom Screener Query (paste into Create New Screener)

Create URL: https://trendlyne.com/fundamentals/screener/create-screener/1/

```text
( Relative returns vs Industry month% > 3 ) AND ( Relative returns vs Sector month% > 3 ) AND ( Trendlyne Momentum Score > 60 ) AND ( Trendlyne Momentum Score > Prev Month Trendlyne Momentum Score ) AND ( Net Profit Qtr Growth YoY % > Industry Net Profit Growth Qtr YoY % ) AND ( Trendlyne Durability Score > 55 ) AND ( Market Capitalization > 500 )
```

> Note: Set **Page Size: 50** before clicking **Export -> This Table** so exports are not truncated to 10 rows.

## Required CSV Columns

`Stock`, `NSE code`, `BSE code`, `ISIN`, `Sector`, `Industry`, `Current Price`, `Market Capitalization`, `Trendlyne Durability Score`, `Trendlyne Valuation Score`, `Trendlyne Momentum Score`, `Prev Month Trendlyne Momentum Score`, `Relative returns vs Industry month%`, `Relative returns vs Sector month%`, `Net Profit Qtr Growth YoY %`, `Industry Net Profit Growth Qtr YoY %`

## Recommended Numeric Filters

```json
{
  "min_dvm_durability": 55,
  "min_market_cap": 500
}
```

## Promotion Command (After Review)

```powershell
python tool_promoter.py --promote rel_momentum_leaders
```
