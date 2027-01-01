# Gas Price Forecast

**A Home Assistant integration exclusively for tracking regular-grade gasoline prices and forecasting potential increases and decreases.**

> **Regular-grade fuel only:** This integration monitors and predicts regular unleaded gasoline prices. Midgrade, premium, and diesel are not supported.

Gas Price Forecast brings average regular gasoline prices from AAA into Home Assistant for your selected U.S. state or metropolitan area. It combines local price history with crude oil prices, wholesale gasoline prices, regional fuel inventories, and other market indicators to estimate how prices may change over the next 1, 3, 7, and 14 days.

Use it to monitor fuel costs, decide when to consider filling up, and create your own Home Assistant automations or notifications when a significant price change is expected.

Everything is configured through the Home Assistant interface. No YAML, separate dashboard card, or cloud AI subscription is required. Forecast calculations and historical storage run in your Home Assistant installation.

## Features

- **Local regular-grade gasoline prices:** Select any of the 50 U.S. states or Washington, DC, then choose an AAA metropolitan area or the statewide average.
- **Historical comparisons:** View current prices alongside yesterday, last week, last month, and last year's averages, when available.
- **Multi-horizon forecasts:** See estimated fuel prices for the next 1, 3, 7, and 14 days.
- **Price-change predictions:** Identify expected increases, decreases, price trends, estimated changes, and the next significant change date.
- **Refueling guidance:** Get a recommended action, the estimated number of days until a price increase, and the expected amount of that increase.
- **Optional AI-assisted predictions:** Research timely energy news using an existing Google Gemini, OpenAI, or Anthropic Claude agent. Compare news-based forecasts against actual prices before allowing controlled adjustments.
- **Independent SQLite history:** Retain local price and forecast learning records beyond Home Assistant Recorder's retention period.
- **Adaptive forecasting:** Evaluate multiple prediction models against actual observations and learn from local price cycles and completed forecasts.
- **Market monitoring:** Track crude oil, wholesale gasoline, and regional gasoline inventories, with optional supplemental market indicators.
- **Data-source resilience:** Use supported fallback sources and continue with explicitly provisional local forecasts when market data is unavailable.
- **Native Home Assistant support:** Configure multiple locations, use entities in existing dashboards, and build custom alerts and automations.

## Entities

### Fuel prices and forecasts

The integration creates the following sensors for regular gasoline when forecasts are enabled. Gas price monitoring also works with forecasting disabled.

| Sensor | Description |
| --- | --- |
| Gas price | Latest AAA average retail price in USD per gallon, with historical comparisons as attributes. |
| Price forecast | Estimated price in seven days, with all four forecast horizons in its attributes. |
| 1-day price forecast | Estimated price in one day. |
| 3-day price forecast | Estimated price in three days. |
| 7-day price forecast | Estimated price in seven days. |
| 14-day price forecast | Estimated price in fourteen days. |
| Predicted price change | Estimated seven-day price difference in USD per gallon. |
| Price trend | Seven-day forecast direction: Rising, Falling, or Stable. |
| Next significant change date | Earliest modeled date on which the projected increase or decrease reaches the configured threshold. |
| Forecast confidence | Empirical directional confidence as a percentage when validation data is sufficient. |

The **Expected Change** sensor for regular gasoline reports **Increase**, **Decrease**, or **No Change**, based on the earliest significant forecast across the four horizons.

### Refueling guidance

These three sensors are created once per configured location when forecasting is enabled. They use regular gasoline.

| Sensor | Description |
| --- | --- |
| Recommended Action | Fill Up Now, Wait, Monitor Prices, No Change Expected, or Collecting data. |
| Days Until Expected Increase | Number of days until the earliest modeled increase reaches the significance threshold. |
| Expected Price Increase | Estimated amount of that same increase in USD per gallon. |

A Fill Up Now or Wait recommendation requires a validated near-term forecast within three days and at least 55% empirical directional confidence. These recommendations are informational estimates, not guarantees.

### Market data and diagnostics

| Entity | Description |
| --- | --- |
| Crude oil price | Crude oil benchmark price in USD per barrel. |
| Wholesale gasoline price | Wholesale gasoline benchmark in USD per gallon; optional. |
| Regional gasoline stocks | EIA regional gasoline inventories in thousands of barrels; optional. |
| Data source status | Connectivity, forecast mode, most recent market observations, source-specific errors, and supplemental market indicators. |
| Database size | Diagnostic measurement of the shared SQLite database and associated files, including when forecasts are disabled. |
| Test EIA connection | Diagnostic button to test the configured EIA API from Home Assistant. |

Additional forecasting indicators, model weights, local cycle estimates, validation results, and forecast intervals are exposed as attributes rather than separate entities.

## How forecasting works

Gas Price Forecast combines local observations with market signals. It does not predict prices at individual gas stations.

1. **Collect local history.** The integration archives daily AAA observations for each configured location in SQLite indefinitely. Forecast computation loads a bounded recent window of up to 450 days, so the archive does not slow down model training. AAA's yesterday and week-ago comparisons help seed the initial history; missing daily prices are not invented.
2. **Analyze market conditions.** Crude oil, wholesale gasoline, inventory levels, regional retail prices, refinery activity, and national gasoline demand are considered when available. The model also considers local price momentum, market-to-retail price spreads, day of week, season, and holidays.
3. **Identify local price cycles.** Completed price cycles help estimate typical price jumps, periods of decline, and the likelihood of another increase.
4. **Evaluate prediction models.** Persistence (no change), momentum, cycle analysis, and regularized regression compete in chronological testing. Models are compared against a no-change baseline, with a separate historical holdout used for evaluation.
5. **Learn from actual outcomes.** Completed forecasts are compared with directly observed AAA prices for their target dates. With sufficient comparable validated results, recent performance can influence model weights and confidence estimates.

During startup, forecasts may be provisional while the integration accumulates enough local history for training and validation. The first forecasts use available observations and market signals; numeric confidence is not fabricated. Reliable evaluation may require several months of collected data.

### Understanding forecast states

| State | Meaning |
| --- | --- |
| Collecting data | Insufficient historical data is the reason a forecast value cannot yet be determined. |
| Unknown | A value cannot be determined for another reason, including no predicted increase with sufficient history. |
| Unavailable | A required observation or source is unavailable, or a coordinator update failed. |
| Numeric value, date, or direction | The integration has a current value or estimated forecast. Forecast attributes identify provisional predictions. |

Valid provisional estimates can still be displayed while history is accumulating. The next significant change date is an approximate forecast horizon, not a guaranteed date of a price change.

When crude oil data is unavailable or stale, the integration continues forecasting with fresh wholesale data when possible (*partial_market*) or local observations (*local_only*). These forecasts are provisional. Missing market observations are never replaced with invented prices.

## Data sources

| Source | Data used | Access |
| --- | --- | --- |
| [AAA Gas Prices](https://gasprices.aaa.com/) | Statewide and metropolitan regular gasoline averages, publication dates, and historical comparisons. | Public website; no API key required. |
| [U.S. Energy Information Administration (EIA)](https://www.eia.gov/) | WTI crude oil spot price, New York Harbor regular gasoline spot price, regional gasoline stocks, refinery utilization, gasoline production, and product supplied. | Public data and a free optional registered API key. Default market provider. |
| [Federal Reserve Economic Data (FRED)](https://fred.stlouisfed.org/) | EIA crude oil and wholesale gasoline series, plus regional regular gasoline retail prices. | Free registered API key for the FRED provider; public CSV feeds are supported as fallbacks. |
| [Trading Economics](https://tradingeconomics.com/commodity/crude-oil) | Historical crude oil and optional gasoline commodity benchmarks. | Optional alternative market provider; a valid API subscription with historical commodity access is required. |

### Market indicators and reference series

- [EIA WTI crude oil spot price](https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s=RWTC&f=D) / [FRED DCOILWTICO](https://fred.stlouisfed.org/series/DCOILWTICO).
- [EIA New York Harbor gasoline spot price](https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s=EER_EPMRU_PF4_Y35NY_DPG&f=D) / [FRED DGASNYH](https://fred.stlouisfed.org/series/DGASNYH).
- [EIA regional gasoline stocks (Midwest example)](https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s=WGTSTP21&f=W).
- [EIA Weekly Petroleum Status Report, Table 2](https://ir.eia.gov/wpsr/psw02.2.csv) — weekly inventory and optional refinery, production, and national product-supplied indicators.
- [FRED regional regular gasoline retail prices (Midwest example)](https://fred.stlouisfed.org/series/GASREGMWW).
- [Trading Economics historical market API](https://docs.tradingeconomics.com/markets/historical/).

Regional indicators use EIA Petroleum Administration for Defense Districts (PADDs), not individual metro areas. U.S. gasoline product supplied is used as a national demand proxy. EIA and FRED spot-price series can fall back to one another when available; Trading Economics benchmarks may differ from EIA spot prices and are not automatically substituted for them. Regional inventories remain EIA-sourced.

## Installation

**Requirements:** Home Assistant 2025.1 or newer (target compatibility), internet access for the selected sources, and HACS for the recommended installation method.

### HACS (recommended)

[Open Gas Price Forecast in HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=tmcb82&repository=HA-Gas-Price-Forecast&category=integration)

1. Open HACS, then choose **Custom repositories** from the three-dot menu.
2. Enter `https://github.com/tmcb82/HA-Gas-Price-Forecast` and select **Integration**.
3. Add the repository and download Gas Price Forecast.
4. Restart Home Assistant.
5. Go to **Settings → Devices & services → Add integration** and search for **Gas Price Forecast**.

### Manual installation

1. Download the repository source and extract it.
2. Copy `custom_components/gas_price_forecast` to the Home Assistant configuration directory, so that `/config/custom_components/gas_price_forecast/manifest.json` exists.
3. Restart Home Assistant and add Gas Price Forecast through **Settings → Devices & services → Add integration**.

### Configuration

Select your state and AAA metro area or statewide average. Regular gasoline is tracked automatically. Then configure the forecast options:

| Option | Default | Description |
| --- | --- | --- |
| Enable forecasts | On | Turn off to monitor AAA prices only. |
| Market data provider | EIA | Choose EIA, FRED, or Trading Economics. |
| EIA API request format | EIA v2 data API | Native v2 or legacy series-ID adapter. |
| Include wholesale gasoline prices | On | Incorporate the wholesale gasoline benchmark. |
| Include regional gasoline stocks | On | Incorporate EIA regional inventory figures. |
| Use additional market indicators | On | Include supplemental regional prices, refinery activity, production, and demand when available. |
| Minimum significant price change | $0.05/gal | Adjustable from $0.01 to $0.50 per gallon. |
| Refresh interval | 6 hours | Adjustable from 3 to 24 hours; missing or stale core market sources are retried hourly. |
| Enable AI-assisted predictions | Off | Optional news research; uses your configured AI provider and may incur API charges. |
| AI news analysis agent | None | Compatible web-search-enabled AI Task or search-only conversation entity. |
| Daily AI analysis time | 12:30 PM Eastern | User-configurable; Eastern daylight saving time handled automatically. |

API keys are entered in their respective password fields. [Register for a free EIA key](https://www.eia.gov/opendata/register.php) or [request a free FRED key](https://fredaccount.stlouisfed.org/apikeys) if needed. Trading Economics requires a separate subscribed key. Never publish your Home Assistant configuration entry or API keys.

AAA normally publishes one average per day, whereas market data follows its own release schedule. Polling more frequently does not necessarily provide a new observation.

Use **Configure** to change options later, or add another integration instance for a different location. To update, download the new version through HACS and restart Home Assistant without removing the existing integration entry; removing an entry deletes its saved forecast history.

**Upgrading from 2.x:** Version 3.0.0 tracks regular gasoline exclusively. Existing regular entity IDs, settings, and saved regular forecasts are retained. Obsolete fuel-grade entities and integration-managed non-regular history are removed during setup; Home Assistant Recorder history is not explicitly purged. Back up your Home Assistant configuration before updating if you need the previous data.

Source requests use HTTPS, bounded response sizes and timeouts. Credential-bearing API requests refuse redirects; unauthenticated public requests may redirect only to recognized HTTPS hosts for the same source. API keys are stored by Home Assistant's config-entry system, not in the history database or sensor attributes. Protect your configuration backups as you would other Home Assistant credentials.

## Optional AI-assisted predictions

Gas Price Forecast can supplement its existing statistical model with daily news about regional refinery disruptions, oil supply, severe weather, and unusual demand. This feature is disabled by default. It reuses an existing Home Assistant [OpenAI](https://www.home-assistant.io/integrations/openai_conversation/), [Google Gemini](https://www.home-assistant.io/integrations/google_generative_ai_conversation/), or [Anthropic Claude](https://www.home-assistant.io/integrations/anthropic/) integration; no new API key is required in Gas Price Forecast.

1. In the chosen AI integration, configure an AI Task that supports data generation with web search enabled. Alternatively, configure a conversation agent with web search enabled and all Home Assistant AI tools disabled. Gemini search may require a dedicated search-only agent. Availability depends on Home Assistant version, provider and model; a standalone AI app or subscription is not an eligible Home Assistant agent.
2. Open Gas Price Forecast → **Configure**, enable AI-assisted predictions, and select the detected agent.
3. Choose the daily research time (Eastern Time, default **12:30 PM**). The scheduled refresh runs independently of the normal polling interval; a missed time is caught up on the next available refresh that day. There is at most one claimed request per location per Eastern calendar day, including failed or interrupted attempts, to avoid duplicate API charges. If the selected agent is unavailable, the standard forecast continues and another normal refresh can check its availability.

The request sends the selected metro, state, petroleum region, and date to the selected AI provider, not API credentials or smart-home sensor data. The provider's own web-search location settings still apply; disable its home-location option if you do not want that additional location context. Search results are treated as untrusted: AI-reported source URLs, publication dates, scope, timing, and direction are screened; only a recognized primary source or two recognized independent news publishers qualify. Links and reports aren't independently retrieved or verified by the integration, and news can still be wrong. Requests time out and malformed, unsupported or failed responses fall back to the statistical forecast. The feature rejects agents configured with Home Assistant tools, rechecks eligibility before a daily request, and does not follow AI-generated links. Source citations are screened for duplicates and malformed URLs; screening does not prove that the article exists or supports the claim.

The model initially compares potential AI adjustments without changing the published forecast. Each horizon learns separately from exact target-date AAA observations, matched by market provider, AI agent, forecast mode and significance threshold. Candidate weights are selected using older comparisons and checked on later comparisons, purging overlapping training targets. At least 12 meaningful paired outcomes are needed (longer horizons may require more), and the adjustment is enabled only when both sets show at least a 5% MAE improvement without lower directional accuracy. It can use a 25% weight, or up to 50% with at least 24 comparisons. The raw modeled news signal is capped at $0.10/gal, so the applied adjustment cannot exceed $0.05/gal. No improvement is guaranteed.

When a qualifying adjustment is applied, price and trend are recalculated together. The original numerical confidence and range are not falsely attributed to the adjusted forecast; the adjusted forecast is provisional until separately calibrated. The statistical model keeps learning from its own unchanged forecast ledger. AI news results, learning metrics and adjustments appear in attributes of the existing Price forecast and Data source status sensors. No new entities are created.

## Historical data and SQLite storage

The integration stores its own SQLite 3 database at `/config/gas_price_forecast/gas_price_forecast.db` (relative to the Home Assistant configuration directory). The database is independent of Home Assistant Recorder, requires no additional dependencies, and survives HACS updates, restarts, and integration reloads.

| Archived data | Retention |
| --- | --- |
| Regular gasoline prices and directly observed daily price changes | Indefinite |
| Issued forecasts, model details, and completed forecast outcomes | Indefinite |
| AI news reports and paired forecast learning outcomes | Indefinite |
| Crude oil, wholesale gasoline, inventories, and supplemental market observations | Five years |

Daily changes are calculated from consecutive directly observed AAA prices through the SQLite `daily_price_changes` view; missing prices are never interpolated. The database retains available records only, not historical data lost before the upgrade. Existing history and learning records migrate automatically from the integration's previous Home Assistant storage file. The previous file is removed only after the database transaction succeeds.

The existing forecasting and live-learning windows are unchanged (up to 450 days of working history, with the model's existing training and evaluation limits). The archive stores longer-term data without loading it all into memory. Repeated refreshes within the same day skip unchanged working rows, while changes and new target-day observations are saved transactionally. The **Data source status** sensor includes `history_storage` counts for the archived observations and forecasts. The **Database size** diagnostic sensor reports the total shared database size, including any SQLite sidecar files, after each successful refresh. It measures the same database across all configured locations, not separate per-location allocations.

Version 3.2.0 automatically adds the AI archive tables to existing SQLite databases. Back up your configuration before upgrading if you need to roll back to a previous database version.

Removing a configured location in **Settings → Devices & services** deletes that location's database records. Removing the last location deletes the database and its associated SQLite files. Remove the integration's configured entries before uninstalling the code through HACS so Home Assistant can run the cleanup hook. Removing the integration does not purge Home Assistant Recorder or existing backups.

## Automations

Use the native Home Assistant automation editor to send a notification when **Expected Change** changes to Increase or Decrease:

1. Open **Settings → Automations & scenes → Create automation**.
2. Select a state trigger for the regular-grade Expected Change sensor.
3. Set the destination state to Increase or Decrease.
4. Optionally require the forecast's `provisional` attribute to be false using a template condition.
5. Add your preferred notification action.

No notifications are sent unless you configure an automation.

## Troubleshooting

Check the **Data source status** entity under **Developer Tools → States** for the affected sources, observation dates, sanitized errors, and active forecast mode.

- If an EIA request returns HTTP 403, try the registered EIA key and the recommended native v2 API format. Use **Test EIA connection** on the integration device page to test the connection from Home Assistant.
- If EIA spot-price requests are still denied, configure FRED as the market provider with a free FRED API key. EIA regional inventory is independent and may use the weekly report fallback; disable it if unavailable.
- If forecasts show Collecting data, leave the integration installed so daily local observations continue to accumulate.
- If AAA data is temporarily inaccessible, the last valid observation may be retained with a warning. Retail data older than one day is considered stale.
- Review Home Assistant system logs for source errors. Report reproducible problems at the [GitHub issue tracker](https://github.com/tmcb82/HA-Gas-Price-Forecast/issues), without including API keys or other credentials.

## Limitations and validation

Forecasts are experimental estimates of regional averages, not predictions of individual station prices or guaranteed savings. Unexpected supply interruptions, market shocks, taxes, and local pricing decisions can cause actual prices to differ significantly. Empirical confidence and forecast intervals reflect historical testing rather than guaranteed accuracy.

This independent integration is not affiliated with AAA, OPIS, EIA, the Federal Reserve Bank of St. Louis, or Trading Economics. Users are responsible for complying with the applicable data-source access and subscription terms. Source access controls are not bypassed.
