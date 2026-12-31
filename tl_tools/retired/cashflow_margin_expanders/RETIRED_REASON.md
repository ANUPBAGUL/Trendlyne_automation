# Retired: cashflow_margin_expanders

- **Retired At**: `2026-12-31T13:30:35`
- **Reason**: Option A pruning: unbacked by any saved Trendlyne screener (0/4 non-circular hits); archive until n>=30 matured outcomes or explicit margin-expansion sleeve requested.
- **Original Path**: `tl_tools/approved/cashflow_margin_expanders/`

## Re-Activation

To restore after backing with a saved Trendlyne screener or new evidence, move this folder
back to `tl_tools/staging/cashflow_margin_expanders/` and run:

```powershell
python tool_promoter.py --promote cashflow_margin_expanders
```
