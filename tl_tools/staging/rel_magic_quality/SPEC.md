# rel_magic_quality

Menu: - rel_magic_quality(rows, top_n) [0pg]: Magic-style high ROCE below sector PE

- **Track**: `long_term`
- **Rank Preset**: `value`
- **Recommended Page Size**: `50`
- **Description**: Magic Formula inspired: high ROCE above sector, PE below sector, clean Sloan/Altman

## Trendlyne Custom Screener Query (paste into Create New Screener)

Create URL: https://trendlyne.com/fundamentals/screener/create-screener/1/

```text
( ROCE Annual % > 20 ) AND ( ROCE Annual % > Sector Return on Capital Employed ROCE ) AND ( PE TTM Price to Earnings > 0 ) AND ( PE TTM Price to Earnings < Sector PE TTM ) AND ( Trendlyne Durability Score > 60 ) AND ( Piotroski Score >= 6 ) AND ( Sloan Ratio >= -10 ) AND ( Sloan Ratio <= 10 ) AND ( Altman Zscore > 2.5 ) AND ( Market Capitalization > 500 )
```

> Note: Set **Page Size: 50** before clicking **Export -> This Table** so exports are not truncated to 10 rows.

## Required CSV Columns

`Stock`, `NSE code`, `BSE code`, `ISIN`, `Sector`, `Industry`, `Current Price`, `Market Capitalization`, `Trendlyne Durability Score`, `Trendlyne Valuation Score`, `Trendlyne Momentum Score`, `ROCE Annual %`, `Sector Return on Capital Employed ROCE`, `PE TTM Price to Earnings`, `Sector PE TTM`, `Piotroski Score`, `Sloan Ratio`, `Altman Zscore`

## Recommended Numeric Filters

```json
{
  "min_dvm_durability": 60,
  "min_market_cap": 500
}
```

## Promotion Command (After Review)

```powershell
python tool_promoter.py --promote rel_magic_quality
```
