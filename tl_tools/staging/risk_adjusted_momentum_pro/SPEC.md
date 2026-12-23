# risk_adjusted_momentum_pro

Menu: - risk_adjusted_momentum_pro(rows, top_n) [0pg]: High momentum, low volatility, consistent upward trend stocks.

- **Track**: `swing`
- **Rank Preset**: `momentum`
- **Recommended Page Size**: `25`
- **Description**: Identifies stocks with strong momentum and low volatility, favoring persistent upward trends over 3-9 month horizons.

## Trendlyne Custom Screener Query (paste into Create New Screener)

Create URL: https://trendlyne.com/fundamentals/screener/create-screener/1/

```text
( Trendlyne Momentum Score > 60 ) AND ( Normalized Momentum Score > 60 ) AND ( % LTP Above 50D SMA > 0 ) AND ( Discount to 52Week High % > -15 )
```

> Note: Set **Page Size: 25** before clicking **Export -> This Table** so exports are not truncated to 10 rows.

## Required CSV Columns

`Stock`, `NSE code`, `BSE code`, `ISIN`, `Sector`, `Market Capitalization`, `Trendlyne Momentum Score`, `Normalized Momentum Score`, `Current Price`

## Recommended Numeric Filters

```json
{
  "min_dvm_durability": 60,
  "min_market_cap": 5000
}
```

## Promotion Command (After Review)

```powershell
python tool_promoter.py --promote risk_adjusted_momentum_pro
```
