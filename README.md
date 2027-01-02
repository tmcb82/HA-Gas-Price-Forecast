# Gas Price Forecast

<img src="custom_components/gas_price_forecast/brand/icon.png" width="96" alt="Gas Price Forecast icon">

**A Home Assistant integration for monitoring regular, mid-grade, premium and diesel fuel prices and forecasting potential price increases and decreases across the United States.**

Gas Price Forecast brings AAA's average fuel prices for your state or metropolitan area into Home Assistant. It analyzes local price history, crude oil prices, wholesale gasoline prices and other fuel-market indicators to estimate how retail fuel prices may change over the next 1, 3, 7 or 14 days.

The integration provides price forecasts, refueling recommendations and historical tracking through native Home Assistant entities. Purpose-specific Material Design Icons reflect forecast direction, refueling recommendations, data collection and market-source connectivity consistently across all selected grades. You can use those entities in your own dashboards, notifications and automations.

**Choose your fuel grades:** Regular unleaded, Mid-Grade, Premium and Diesel. Select any combination during setup or change it later under Configure. Each selected fuel has its own retail price, forecasts, confidence and learning history. Regular is selected by default. No custom dashboard card or YAML configuration is required.

## Installation

### Requirements

- Home Assistant 2025.1 or newer (minimum target version).
- An internet connection to retrieve fuel-price and market data.
- [HACS](https://www.hacs.dev/) for the recommended installation method.
- No paid API or AI subscription is required for basic operation.

### Install with HACS (recommended)

[Open Gas Price Forecast in HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=tmcb82&repository=HA-Gas-Price-Forecast&category=integration)

1. Open **HACS** in Home Assistant.
2. Select **Custom repositories** from the three-dot menu.
3. Add the following repository URL:

   ```
   https://github.com/tmcb82/HA-Gas-Price-Forecast
   ```

4. Select **Integration** as the repository type and click **Add**.
5. Find **Gas Price Forecast** in HACS and download it.
6. Restart Home Assistant.
7. Open **Settings → Devices & services → Add integration** and search for **Gas Price Forecast**.

### Manual installation

1. Download the integration from the [GitHub repository](https://github.com/tmcb82/HA-Gas-Price-Forecast).
2. Extract the download and copy the `custom_components/gas_price_forecast` folder into your Home Assistant configuration directory.
3. Confirm that `/config/custom_components/gas_price_forecast/manifest.json` exists.
4. Restart Home Assistant.
5. Open **Settings → Devices & services → Add integration** and select **Gas Price Forecast**.

### Configure your location

1. Select your U.S. state or Washington, DC.
2. Choose an available AAA metropolitan area or the statewide average.
3. Select one or more fuel grades, choose whether to enable forecasting, and select a market data provider.
4. Enter any required API credentials and adjust the optional settings.
5. Complete setup. Home Assistant creates the applicable sensors automatically.

Add another integration instance to monitor a different location. Change an existing instance's forecast settings through **Settings → Devices & services → Gas Price Forecast → Configure**.

### Configuration options

| Setting | Default | Description |
| --- | --- | --- |
| Fuel grades | Regular | Select any combination of Regular, Mid-Grade, Premium and Diesel. |
| Enable forecasts | On | Enable price predictions, market monitoring and refueling guidance. Turn off for AAA price monitoring only. |
| Market data provider | EIA | Choose EIA, FRED or Trading Economics. |
| EIA API key | Optional | Use a free registered EIA key for authenticated data requests. |
| EIA API request format | Native v2 | Choose the recommended v2 data API or legacy v2 series-ID adapter. |
| FRED API key | Blank | Required when FRED is the selected forecast provider; can also support spot-price fallbacks. |
| Trading Economics API key | Blank | Required for the Trading Economics provider; subscription must include the necessary historical market data. |
| Include wholesale fuel prices | On | Include gasoline and/or ultra-low-sulfur diesel wholesale benchmarks according to the selected fuels. |
| Include regional fuel inventories | On | Include EIA gasoline stocks for gasoline grades and distillate stocks for diesel. |
| Use additional market indicators | On | Include available regional retail prices, refinery activity, production and national demand indicators. |
| Minimum significant price change | $0.05/gal | Threshold used to identify a meaningful price change; adjustable from $0.01 to $0.50/gal. |
| Refresh interval | 6 hours | Adjustable from 3 to 24 hours. Missing or stale core market data is retried hourly. |
| Enable AI-assisted predictions | Off | Supplement forecasts with Tavily-powered news retrieval and built-in analysis three times per day. |
| Tavily API key | Blank | Required for optional news analysis; register for a free key. |
| Gemini analysis agent (optional) | Disabled | Select a compatible Gemini 3.5 Flash-Lite AI Task or Conversation agent for independent analysis of Tavily's news excerpts. |

Register for a free [EIA API key](https://www.eia.gov/opendata/register.php) or [FRED API key](https://fredaccount.stlouisfed.org/apikeys), if needed. API keys are entered through the Home Assistant interface. Never share credentials in GitHub issues or diagnostic logs.

## What it does

The integration combines current retail fuel prices with historical observations and market conditions. Its statistical forecasting system evaluates multiple approaches, including price persistence, momentum, recurring local price cycles and regularized regression.

It considers:

- Recent movements in each selected local retail fuel price.
- Crude oil and the appropriate wholesale gasoline or diesel price changes.
- Regional gasoline or distillate inventories and applicable supplemental market indicators.
- Market-to-retail price spreads, seasonal patterns, weekdays and holidays.
- Historical price cycles and the performance of completed forecasts.

Forecast models are evaluated chronologically against actual observations and compared with a no-change baseline. As enough validated outcomes accumulate, the integration can adapt its model weights and estimate confidence from historical performance.

Each grade uses the same statistical forecasting methods, but trains and validates independently using its own actual prices. Gasoline grades share gasoline market indicators; diesel uses ultra-low-sulfur diesel wholesale prices and regional distillate stocks, together with crude oil and available refinery-utilization data. Gasoline-specific retail, production and demand indicators are not used for diesel.

The first forecasts may be provisional while local history is being collected. Market conditions and retail prices can change unexpectedly; forecasts estimate regional averages, not the price at a particular gas station or a guaranteed future change date. Numeric confidence is shown only when appropriate validation data is available.

## Features

- **Local price monitoring:** Track selected fuel-grade averages for any supported U.S. state, Washington, DC, or an AAA metropolitan area.
- **Historical comparisons:** See the current price alongside yesterday, last week, last month and last year's averages, when published by AAA.
- **Price forecasts:** View estimated prices over 1-, 3-, 7- and 14-day horizons.
- **Expected changes:** Detect projected increases or decreases, estimate their size and identify the earliest significant modeled change.
- **Refueling guidance:** Receive a recommended action, estimated days until an increase and expected increase amount.
- **Adaptive learning:** Compare previous forecasts with actual observed prices and improve model selection as evidence accumulates.
- **AI-assisted research:** Optionally retrieve timely energy-market news with Tavily three times daily and evaluate it locally using built-in market-event rules, with optional independent Gemini analysis.
- **Market-source fallbacks:** Continue with provisional forecasts from available market or local retail data when a core market source is unavailable.
- **Independent history:** Archive daily fuel-grade observations and forecast learning data in a dedicated SQLite database outside Home Assistant Recorder.
- **Native Home Assistant entities:** Use sensor states and attributes in dashboards, automations and notifications, without a dedicated card.
- **Multiple locations:** Monitor separate states or metropolitan areas within a single Home Assistant installation.

### Sensors and diagnostic entities

| Entity | Description |
| --- | --- |
| Gas price | Current AAA average price for the selected fuel in USD/gal. Historical price comparisons and dates are available as attributes. |
| Price forecast | Seven-day price estimate, with all four forecast horizons available in its attributes. |
| 1-day price forecast | Estimated price in one day. |
| 3-day price forecast | Estimated price in three days. |
| 7-day price forecast | Estimated price in seven days. |
| 14-day price forecast | Estimated price in fourteen days. |
| Predicted price change | Estimated seven-day price difference in USD/gal. |
| Price trend | Seven-day direction: Rising, Falling or Stable, when determined. |
| Expected Change | Increase, Decrease or No Change, based on the earliest significant modeled change. |
| Next significant change date | Earliest forecast horizon reaching the configured significance threshold. |
| Forecast confidence | Empirical directional confidence percentage, when sufficient validation data exists. |
| Recommended Action | Fill Up Now, Wait, Monitor Prices, No Change Expected or Collecting data. |
| Days Until Expected Increase | Days until the earliest modeled significant price increase. |
| Expected Price Increase | Estimated amount of that increase in USD/gal. |
| Crude oil price | Crude oil benchmark in USD/barrel. |
| Wholesale gasoline price | Optional wholesale gasoline benchmark in USD/gal. |
| Regional gasoline stocks | Optional regional EIA gasoline inventories in thousands of barrels. |
| Wholesale diesel price | Optional New York Harbor ultra-low-sulfur diesel benchmark in USD/gal. |
| Regional distillate stocks | Optional regional EIA distillate fuel oil inventories in thousands of barrels. |
| Data source status | Market connectivity, source errors, observation dates, forecast mode and additional market indicators. |
| Database size | Total shared SQLite database size, including associated SQLite files. |
| AI-Assisted Predictions | Diagnostic status: Enabled or Disabled, based on the forecast and AI settings. |
| AI Source | Tavily, or Tavily + Google Gemini when optional Gemini analysis is configured; None when AI assistance is disabled. Actual Gemini availability and selected forecast methods appear in the AI news diagnostics. |
| Last Successful AI-Assisted Update | Date and time of the last successful AI research report, displayed in the configured Home Assistant time zone (for example, `1/1/2027 9:07 PM`). The original UTC completion timestamp is available as an attribute. |
| Request AI-Assisted Update | Diagnostic button that immediately requests fresh Tavily market news and runs local and configured optional Gemini analysis, including after a failed scheduled attempt. Unavailable when AI assistance is disabled. |

Each selected grade gets its own retail price sensor and the same 13 forecasting and recommendation sensors when forecasting is enabled. Existing regular-grade entity names and IDs are unchanged; additional grades use Mid-Grade, Premium or Diesel prefixes (for example, Premium Expected Change or Diesel Recommended Action). Crude oil, diagnostics and the appropriate wholesale and inventory sensors are shared, rather than duplicated for every grade. With forecasting disabled, only selected retail price sensors, Database size and the three AI diagnostic sensors are created; existing disabled forecast entity registry IDs are retained for when forecasting is re-enabled. The wholesale and inventory sensors depend on the selected grades and their corresponding settings. Additional model details, validation results, forecast intervals, AI results and supporting data appear as attributes rather than separate entities.

Refueling recommendations of Fill Up Now or Wait require a validated forecast within three days with at least 55% directional confidence. They are informational estimates, not guarantees.

### Optional AI-assisted predictions

AI assistance is disabled by default. When enabled, Tavily is the only news provider; it retrieves recent energy-market reports, and Gas Price Forecast analyzes the screened excerpts locally. Local analysis works without any separate AI agent or subscription. Optionally add Google Gemini 3.5 Flash-Lite to analyze the same retrieved evidence independently.

**Automatic research schedule (U.S. Eastern Time)**

| Time | Purpose |
| --- | --- |
| 6:30 AM | Capture overnight global supply developments, regional outages and early-morning demand news. |
| 12:30 PM | Capture morning developments, including the main [EIA weekly petroleum release](https://www.eia.gov/petroleum/supply/weekly/schedule.php). |
| 5:30 PM | Capture afternoon trading and market developments, after the main U.S. energy futures settlement window. |

The schedule runs every day, including weekends, and automatically follows Eastern daylight saving time. These are practical news-coverage windows, not statistically proven optimal times for every fuel or metro.

To enable it:

1. Obtain a free API key from [Tavily](https://app.tavily.com/).
2. Open Gas Price Forecast's **Configure** options and enable AI-assisted predictions.
3. Enter the Tavily API key and save. Press **Request AI-Assisted Update** on the device page to retrieve news immediately.

Each scheduled update makes up to three basic Tavily searches, shared by all fuel grades. That is up to nine credits per day, approximately 270 per 30-day month (279 in a 31-day month) for one configured location, within Tavily's [1,000 free monthly credits](https://docs.tavily.com/sdk/python/quick-start) if other usage does not consume the allowance. Additional locations and manual updates use additional credits. With Gemini disabled no model calls are made. Tavily remains the only web-search provider.

The integration persists a separate claim for each of the three daily research windows, including failed or interrupted attempts. A restart or reload cannot repeat a claimed scheduled window; after downtime the next refresh catches up only the latest elapsed window, not every missed window. Manual requests cannot overlap automatic requests. A manual update satisfies an unclaimed elapsed window, or is archived as an extra request without canceling later scheduled windows. The last successful update is restored from SQLite after restarts and retained across unsuccessful attempts or disabling AI. A successful search with no qualifying news counts as a successful update. The last-successful-update sensor displays Disabled when AI assistance is off, Collecting data before the first successful result, and thereafter the date and time of the most recent success in Home Assistant’s configured time zone.

Tavily receives market-search queries containing selected fuel products, metro, state and petroleum region. Search is restricted to approved official and reputable news publishers; at most 15 unique recent dated excerpts are screened per update. Built-in rules match explicit completed or ongoing supply disruptions, restarts, shortages and unusual demand events with relevant fuel products and geography. Ordinary commodity price movements, routine inventory reports, speculative news, ambiguous or unrelated reports are not treated as additional signals. Each accepted event must have an official source or two independent reputable publishers with corroborating wording. The integration deduplicates articles, limits repeated event categories, reduces the signal's duration as evidence ages, and uses the retrieved original URLs and estimated publication/update dates. Neither full articles nor rule interpretations are independently verified.

**Optional Gemini analysis**

1. In Home Assistant, configure the [Google Gemini integration](https://www.home-assistant.io/integrations/google_generative_ai_conversation/) with your Gemini API key.
2. Add a data-generating **AI Task** (recommended) or a Conversation agent. Set its model to `gemini-3.5-flash-lite` (clear recommended model settings if needed to set the model explicitly). Disable **Google Search**, all external tools and Home Assistant control tools. A Conversation agent must be read-only; live conversation and other AI providers are not supported.
3. Open Gas Price Forecast's **Configure** options, keep AI-assisted predictions enabled and select that entity in **Gemini analysis agent (optional)**. Save, then press **Request AI-Assisted Update** to run a fresh analysis.

The integration shares one Tavily retrieval and at most one Gemini service request across all selected fuel grades during each research window. With Gemini enabled, this means up to three model requests per day (93 in a 31-day month) per configured location, plus explicit manual requests. Gemini [standard text input and output are free within the model's available free-tier limits](https://aistudio.google.com/docs/pricing#gemini-3.5-flash-lite); check your project's [active rate limits](https://aistudio.google.com/rate-limit). Google Search grounding is not required, and the integration rejects agents configured to use it. Model quota and billing are separate from Tavily credits; if the selected project uses paid billing, its usage may incur charges. Google may use free-tier submissions to improve its products under its [terms](https://aistudio.google.com/docs/terms). The model receives only screened public news excerpts, the selected metro/state and petroleum region, selected fuel products and date—not API keys, Home Assistant device data or price history. No model request is made if Tavily provides no qualifying dated articles.

Gemini's task output uses a structured status and bounded event list. Citations must identify articles actually retrieved by Tavily and quote text found in the supplied excerpts. Each event must have sufficient approved-source evidence, with applicable fuel products, bounded duration and direction; duplicate or contradictory reported effects are rejected. The integration uses the retrieved publisher, original URL and estimated article date, never a guessed model URL or date. Article interpretation is still provisional and not independently verified. A missing, changed, unavailable or rate-limited Gemini agent, timeout, invalid response or unsupported citations automatically leaves the locally analyzed news forecast available. The integration does not retry Gemini in the same scheduled window.

**How learning selects a forecast**

The statistical model remains the baseline. Both local rules and optional Gemini produce independent, bounded candidate signals; their adjustments are never added together. Each method's first comparable daily forecast per fuel and horizon is retained separately. An irrelevant or expired news signal does not consume that day's learning slot; when either method has a meaningful signal, both candidates remain eligible for a paired comparison. Historical local-only observations remain valid for local learning; direct Gemini-versus-local comparisons require the same research report, target date, origin price, baseline change and realized price outcome. Three research windows can update the candidate signal but do not count as three independent learning observations.

At least 12 meaningful comparable outcomes are needed for learning, with at least six older training and six recent holdout outcomes whose targets do not leak across the validation boundary. The local analyzer must demonstrate at least 5% mean absolute error improvement without reduced directional accuracy before it alters a published forecast. Gemini is eligible only if its learned weight beats both the baseline and the train-selected local alternative on the paired holdout, and beats the local alternative on the training sample, using the same improvement and directional requirements. Otherwise local analysis (or the unadjusted statistical forecast) is used. The applied adjustment is limited to $0.05/gal per horizon; only one analyzer can be active. Analysis starts in comparison-only mode for the optional Gemini method, so improvement is learned from real observations rather than assumed. Data source status includes `gemini_status`, `gemini_warning` when applicable, independent learning, paired validation results, and the selected analyzer by horizon; a successful Tavily/local update remains successful when optional Gemini fails.

### Historical data and learning

The integration stores data in its own SQLite 3 database:

```
/config/gas_price_forecast/gas_price_forecast.db
```

This database is independent of Home Assistant Recorder, so Recorder's retention settings do not limit the integration's archived learning data. Routine saves write only changed observations and forecasts, including across calendar days. Full AI news and forecast details remain available as live sensor attributes; the integration’s SQLite archive retains reports, baseline forecasts and learning comparisons; duplicate bulky news reports and multi-horizon forecast dictionaries are excluded from Home Assistant Recorder to keep scalar sensor history available and avoid oversized-attribute warnings. If a temporary disk or SQLite write error occurs, current prices and forecasts remain available; the Data source status sensor reports the storage warning under its history storage attributes, and the next poll retries persistence.

| Archived information | Retention |
| --- | --- |
| Selected fuel-grade price observations and daily price changes | Indefinite |
| Issued forecasts, model details and completed forecast outcomes | Indefinite |
| AI research and paired forecast-learning outcomes | Indefinite |
| Market and supplemental indicator observations | Five years |

Forecast calculations use a bounded working history of up to 450 days; the entire archive is not loaded for prediction. Missing observations are not interpolated as actual prices. The **Database size** diagnostic sensor reports the total size shared by all configured locations.

Historical data survives ordinary restarts, reloads and HACS updates. The SQLite schema upgrade automatically preserves existing regular-grade price, forecast and AI-learning records. Deselected grades stop updating and their entities are removed, but their archived history is retained so it can be reused if the grade is selected again. Data deleted by earlier regular-only versions cannot be recovered from the current database.

**Removing a location:** Deleting a configured integration entry removes its saved records. Removing the last location also deletes the integration's database and associated files. Remove entries through Home Assistant before uninstalling the code through HACS. Home Assistant Recorder history and existing backups are not purged.

### Database maintenance

Open **Settings → Devices & services → Gas Price Forecast → Configure → Repack Database**. The Configure menu also contains **Configure settings** for the existing integration settings. Repacking is a manual maintenance action, not a scheduled task or dashboard card.

- A read-only preview shows the current database size, how much space SQLite identifies as unused whole pages, available disk space and the space required for maintenance. It skips automatically unless both 256 KiB and 5% of database pages can be reclaimed. The estimate is not a guaranteed final size; retained history cannot be compressed away.
- When maintenance is worthwhile, Home Assistant displays **Are you sure you want to repack?** with separate **No** and **Yes** choices. **No** makes no changes. The free-page estimate and free disk space are checked again after confirmation.
- The operation runs in Home Assistant's executor under the shared archive lock. It checks for enough temporary space to keep a full backup and allow SQLite's temporary repacking files, creates a private verified SQLite snapshot, runs `VACUUM`, and reopens the database. Full integrity and foreign-key checks plus a comparison of the schema and every stored record must pass before the temporary backup is removed. The operation does not purge historical data or change forecast models.
- The **Database size** sensor updates on completion for all loaded locations. Its `last_repack` attribute reports the operation status, timestamp, original size, resulting size, recovered bytes when known and retained backup size. These result attributes are live diagnostics for the current integration session.
- If repacking fails, the integration verifies the original or attempts to restore it from the verified snapshot. A backup is retained after a failure or interrupted run. On the next database access, a pending verified snapshot is checked before new writes; a missing or corrupt archive can be restored when safe. A structurally valid archive with different contents after an interruption is not overwritten, because it may contain newer data. If recovery cannot safely finish, the backup is retained and a warning is reported; do not delete it. A successful subsequent repack clears retained maintenance snapshots. Removing a location also removes any retained temporary snapshot containing that location, after the archived location has been deleted.

The database is managed exclusively by the integration. Do not edit it with external SQLite tools while maintenance is running. Repacking can temporarily delay history writes and use significant disk I/O, so it is best reserved for substantial unused space, such as after removing a location. It does not improve prediction accuracy. The integration's database maintenance does not affect Home Assistant Recorder.

### Use with automations

Create a Home Assistant automation that triggers when **Expected Change** becomes Increase or Decrease. You can send a notification, check the expected increase amount or use the forecast's `provisional` attribute as a template condition. No notifications are sent automatically unless you configure an automation.

## Troubleshooting

Start with the **Data source status** sensor under **Developer Tools → States**. Useful attributes include:

- `retail_date` and `retail_warning` — latest AAA publication and retail-source issues.
- `market_states` and `market_errors` — status and sanitized errors for each enabled market source.
- `market_sources` and `market_observations` — active data sources and observation dates.
- `forecast_mode` and `forecast_modes` — overall and per-fuel modes indicating how available data is being used.
- `history_storage` and `ai_news` — archived record counts and optional AI analysis status.

### Common issues

| Symptom | What to check |
| --- | --- |
| Integration does not appear after installing | Verify the HACS repository type is Integration, confirm the files were downloaded, and restart Home Assistant. |
| AAA fuel price is unavailable | Check internet access, the configured location and AAA publication date. Retail observations more than one day old are considered stale. If AAA does not publish a selected grade for an area, that grade is unavailable without blocking the others. |
| Market data unavailable / `market_data_unavailable` | Read `market_errors`. AAA may still work independently; a local-only forecast can remain available. |
| EIA HTTP 403 | Check the `market_errors` attribute on **Data source status** after a normal refresh. Confirm the registered key and native v2 request format. An HTML denial page is not proof that the key is invalid; the request may be blocked upstream. |
| FRED timeouts or unavailable market sources | Check Home Assistant's network access, DNS and provider status. If EIA spot prices are denied, try the FRED provider with a valid free key. Regional inventory is independently sourced from EIA and can be disabled if unavailable. |
| Trading Economics data unavailable | Verify the API credentials and that the subscription includes historical commodity data. An unavailable crude oil history does not suppress an independently available gasoline history. Rate-limited requests are deferred until the next refresh. |
| Collecting data | Leave the integration installed so it can accumulate real daily price observations and completed forecast outcomes. |
| Unknown forecast value | The value cannot be determined for a reason other than insufficient history, or no applicable event is predicted. Check the forecast attributes. |
| Tavily news search not configured or fails | Enter the Tavily API key in Configure. Check the key, network access and your Tavily credit balance. Under Data source status, check the AI news error detail. The statistical forecast remains active. |
| Tavily quota or rate limit exceeded | Check your Tavily monthly credit balance and the number of configured locations/manual updates. A failed request does not automatically retry in the same scheduled window. The next research window or a manual update can try again. |
| Gemini agent is not listed | Configure a Gemini AI Task or Conversation entity with the exact model `gemini-3.5-flash-lite` and Google Search, external and HA control tools disabled. The supported entity must expose its appropriate Home Assistant service. You can always select Disabled and use Tavily-only analysis. |
| Gemini quota exceeded, invalid response or unavailable | Check `gemini_status` / `gemini_warning` under AI news in Data source status. Disable Google Search, verify the selected model and your [project rate limits](https://aistudio.google.com/rate-limit), and prefer an AI Task. Local analysis continues; retry manually or wait for the next scheduled window. |
| AI news reports no qualifying evidence | No sufficiently recent, relevant or corroborated physical fuel-market event was recognized. This is a successful research update, not an API error; the statistical forecast remains active. |
| AI does not change the forecast yet | This is expected during comparison-only learning or when the evidence fails validation. The integration continues using the statistical forecast. |
| Database size is increasing | This is expected as the integration retains historical observations and learning records independently of Recorder. |

### Forecast modes

| Mode | Meaning |
| --- | --- |
| `market` | Fresh crude oil data is available to the forecast model. |
| `partial_market` | The fuel's wholesale benchmark is available, but crude oil data is missing or stale. Forecasts are provisional. |
| `local_only` | The fuel's core market data is missing or stale. Forecasts use local history and any applicable supplemental indicators and remain provisional. |

Review Home Assistant system logs for additional details. Report reproducible problems at the [GitHub issue tracker](https://github.com/tmcb82/HA-Gas-Price-Forecast/issues), including the integration version, Home Assistant version, affected entity and sanitized diagnostic attributes. Do not include API keys or other credentials.

### Updating the integration

Download updates through HACS and restart Home Assistant. **Do not remove an existing integration entry to update it**, because removal deletes that location's archived history.

## Data sources

| Source | Information used | Access |
| --- | --- | --- |
| [AAA Gas Prices](https://gasprices.aaa.com/) | Statewide and metropolitan regular, mid-grade, premium and diesel averages, publication dates and historical comparisons. | Public website; no API key. |
| [U.S. Energy Information Administration (EIA)](https://www.eia.gov/) | WTI crude oil spot prices, New York Harbor regular gasoline and ultra-low-sulfur diesel spot prices, regional gasoline and distillate inventories, refinery utilization, gasoline production and national gasoline product supplied. | Default provider; free public data and an optional registered API key. |
| [Federal Reserve Economic Data (FRED)](https://fred.stlouisfed.org/) | EIA crude oil, gasoline and diesel spot-price series, plus regional regular gasoline retail prices. | Free registered API key for the selected FRED provider; supported public CSV fallbacks. |
| [Trading Economics](https://tradingeconomics.com/commodity/crude-oil) | Historical crude oil and optional gasoline commodity benchmarks. Diesel wholesale and distillate inventory data continue to use EIA/FRED as applicable. | Optional alternative provider; valid API subscription required. |
| [Tavily Search](https://docs.tavily.com/documentation/api-reference/endpoint/search) | Recent official and reputable news excerpts for AI-assisted market analysis. | Only news retrieval provider when optional AI assistance is enabled; free registered key available. |
| [Google Gemini 3.5 Flash-Lite](https://aistudio.google.com/docs/models/gemini-3.5-flash-lite) | Optional independent analysis of the retrieved Tavily excerpts, not a market-data or web-search source. | Existing compatible Home Assistant Gemini entity; usage subject to project quota and billing. |

Reference series and endpoints:

- [EIA WTI crude oil](https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s=RWTC&f=D) and [FRED DCOILWTICO](https://fred.stlouisfed.org/series/DCOILWTICO).
- [EIA New York Harbor regular gasoline](https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s=EER_EPMRU_PF4_Y35NY_DPG&f=D) and [FRED DGASNYH](https://fred.stlouisfed.org/series/DGASNYH).
- [EIA New York Harbor ultra-low-sulfur diesel](https://www.eia.gov/dnav/pet/hist/eer_epd2dxl0_pf4_y35ny_dpgD.htm) and [FRED DDFUELNYH](https://fred.stlouisfed.org/series/DDFUELNYH).
- [EIA regional distillate inventories (Midwest example)](https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s=WDISTP21&f=W).
- [EIA regional gasoline inventories (Midwest example)](https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s=WGTSTP21&f=W).
- [EIA Weekly Petroleum Status Report, Table 2](https://ir.eia.gov/wpsr/psw02.2.csv).
- [FRED regional regular gasoline prices (Midwest example)](https://fred.stlouisfed.org/series/GASREGMWW).
- [Trading Economics historical market API](https://docs.tradingeconomics.com/markets/historical/).

Regional data uses EIA Petroleum Administration for Defense Districts (PADDs), rather than individual metropolitan areas. National gasoline product supplied serves as a demand proxy. EIA and FRED spot-price observations, including diesel, may serve as fallbacks for one another, but Trading Economics benchmarks are not automatically substituted for EIA spot prices. AAA and market data follow their own publication schedules, so more frequent polling does not necessarily provide newer data.

Source connections use HTTPS, an explicit approved-source hostname list, bounded response sizes and restricted redirects. Authentication and rate-limit denials defer further EIA API requests for the current poll. Trading Economics commodity identifiers and retrieved news metadata are validated before use. Credential-bearing API requests are limited to the corresponding authorized API hosts and do not follow redirects. API credentials are stored by Home Assistant's config-entry system, not in the integration's historical database or sensor attributes. New SQLite history files and their containing directory are created with owner-only permissions where supported; existing file permissions are preserved. Protect your Home Assistant configuration and backups accordingly.

## MIT License

Gas Price Forecast is released under the [MIT License](LICENSE). You are free to use, modify and distribute the integration, including for commercial purposes, provided the copyright notice and license are retained.

The software is provided as is, without warranty. The MIT License covers the integration's software and documentation; it does not grant rights to third-party data, websites, names or trademarks. Access to source data remains subject to the respective providers' terms.

