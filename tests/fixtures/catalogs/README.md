# Tracked test fixtures

These files are static snapshots copied from the runtime `data/` directory so the
offline test suite is reproducible on a clean clone (`data/` and `exports/` are
gitignored runtime directories).

| File | Used for |
| --- | --- |
| `trendlyne_atlas.json` | Semantic atlas tests |
| `trendlyne_param_ontology.json` | Parameter ontology tests |
| `trendlyne_params_india.json` | Basic catalog / spec validation |
| `trendlyne_params_india_full.json` | Full catalog validation and ontology rebuild |
| `examples.json` | Golden-example prompt helper |
| `playbook.json` | Playbook rule matching |
| `research_library.json` | Platform Scout research frameworks |

These fixtures contain no secrets, credentials, portfolio data, or live market
results. Tests should read them instead of the ignored runtime `data/` folder.
