# smart_delivery_insider

Menu: - smart_delivery_insider(rows, top_n) [0pg]: Rising delivery % with insider/promoter accumulation

- **Track**: `long_term`
- **Rank Preset**: `quality`
- **Recommended Page Size**: `50`
- **Description**: Rising delivery % vs day & month with insider/SAST or promoter buying & low pledge

## Trendlyne Custom Screener Query (paste into Create New Screener)

Create URL: https://trendlyne.com/fundamentals/screener/create-screener/1/

```text
( Delivery% volume end of day > Delivery% volume Avg Month ) AND ( Delivery% volume end of day > Delivery% volume Prev end of day ) AND ( ( Insider & SAST Buys as %Total Shares Last Quarter > 0.25 ) OR ( Promoter holding change QoQ % > 0.1 ) ) AND ( Promoter holding pledge percentage % Qtr < 5 ) AND ( Trendlyne Durability Score > 55 ) AND ( Market Capitalization > 500 )
```

> Note: Set **Page Size: 50** before clicking **Export -> This Table** so exports are not truncated to 10 rows.

## Required CSV Columns

`Stock`, `NSE code`, `BSE code`, `ISIN`, `Sector`, `Industry`, `Current Price`, `Market Capitalization`, `Trendlyne Durability Score`, `Trendlyne Valuation Score`, `Trendlyne Momentum Score`, `Delivery% volume end of day`, `Delivery% volume Avg Month`, `Delivery% volume Prev end of day`, `Insider & SAST Buys as %Total Shares Last Quarter`, `Promoter holding change QoQ %`, `Promoter holding pledge percentage % Qtr`, `Is Stock in PE Sell Zone`

## Recommended Numeric Filters

```json
{
  "min_dvm_durability": 55,
  "min_market_cap": 500
}
```

## Promotion Command (After Review)

```powershell
python tool_promoter.py --promote smart_delivery_insider
```
