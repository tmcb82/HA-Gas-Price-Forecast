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
| Enable AI-assisted predictions | Off | Supplement forecasts with daily news analysis using a compatible existing AI agent. |
| AI news search method | Tavily search (recommended) | Retrieve recent articles with Tavily, or explicitly opt into the AI provider's own web search. |
| Tavily API key | Blank | Required for Tavily news search; register for a free key. |
| AI news analysis agent | None | Select an eligible AI Task or conversation agent configured for the chosen search method. |
| Daily AI analysis time | 12:30 PM Eastern | Configurable research time, with daylight saving time handled automatically. |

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
- **AI-assisted research:** Optionally retrieve timely energy-market news with Tavily and evaluate it through an eligible OpenAI, Google Gemini or Anthropic Claude agent.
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
| AI Source | Selected AI provider: Google Gemini, Anthropic Claude or OpenAI ChatGPT; None when AI assistance is disabled. If the selected agent cannot be identified, the state is Unknown. |
| Last Successful AI-Assisted Update | Time since the last successful AI research report, displayed in seconds, minutes, hours or days. The actual UTC completion timestamp is available as an attribute. |
| Request AI-Assisted Update | Diagnostic button that immediately requests fresh AI market news using the configured agent, including after a failed daily attempt. Unavailable when AI assistance is disabled. |
| Test EIA connection | Diagnostic button that tests the configured EIA API connection from Home Assistant. |

Each selected grade gets its own retail price sensor and the same 13 forecasting and recommendation sensors when forecasting is enabled. Existing regular-grade entity names and IDs are unchanged; additional grades use Mid-Grade, Premium or Diesel prefixes (for example, Premium Expected Change or Diesel Recommended Action). Crude oil, diagnostics and the appropriate wholesale and inventory sensors are shared, rather than duplicated for every grade. With forecasting disabled, only selected retail price sensors, Database size and the three AI diagnostic sensors are created; existing disabled forecast entity registry IDs are retained for when forecasting is re-enabled. The wholesale and inventory sensors depend on the selected grades and their corresponding settings. Additional model details, validation results, forecast intervals, AI results and supporting data appear as attributes rather than separate entities.

Refueling recommendations of Fill Up Now or Wait require a validated forecast within three days with at least 55% directional confidence. They are informational estimates, not guarantees.

### Optional AI-assisted predictions

AI assistance is disabled by default. It supplements, but does not replace, the local statistical model by researching recent events such as refinery outages, crude oil supply disruptions, severe weather and unusual gasoline or diesel demand.

Supported Home Assistant providers:

- [OpenAI](https://www.home-assistant.io/integrations/openai_conversation/)
- [Google Gemini](https://www.home-assistant.io/integrations/google_generative_ai_conversation/)
- [Anthropic Claude](https://www.home-assistant.io/integrations/anthropic/)

**Default method: Tavily search + AI analysis**

Tavily retrieves recent market news, then the selected AI agent evaluates the supplied article excerpts. This avoids reliance on the AI provider's own search-grounding allowance. The integration makes up to three basic searches and one AI request per daily analysis, shared by all selected fuel grades. A month of daily updates for one location uses approximately 90 Tavily credits (up to 93 in a 31-day month), within Tavily's [1,000 free monthly credits](https://docs.tavily.com/sdk/python/quick-start) if no other usage consumes the allowance. Manual requests and additional locations use more credits. AI model usage is separate and remains subject to the selected provider's quotas and fees.

To enable it:

1. Obtain a free API key from [Tavily](https://app.tavily.com/).
2. Configure a supported Home Assistant AI Task that supports data generation, or a conversation agent. **Disable its built-in web search, external tools and Home Assistant control tools.** For Gemini, uncheck **Enable Google Search tool** and set Home Assistant control to **No control**; disable recommended settings if needed to access these options.
3. Open Gas Price Forecast's **Configure** options. Enable AI-assisted predictions and leave **AI news search method** set to **Tavily search (recommended)**.
4. Enter the Tavily API key, select your analysis agent, and choose a daily analysis time. Save and press **Request AI-Assisted Update** on the integration's device page to try it immediately.

A standalone AI website or subscription is not enough; a compatible Home Assistant agent must be configured. No separate AI model API key is entered in Gas Price Forecast. If you already enabled AI assistance in an earlier version, configure the Tavily key and disable the agent's search tool, or deliberately select **AI provider web search** and leave its search tool enabled. The integration never automatically switches to provider web search or retries a failed search, avoiding unexpected grounding charges. A missing key, search denial, timeout or quota exhaustion leaves the normal forecast active.

The default analysis time is **12:30 PM Eastern**. Automatic research is limited to one claimed attempt per configured location per Eastern calendar day, including failed or interrupted requests, to avoid duplicate charges. Press **Request AI-Assisted Update** in the device diagnostics to request fresh news immediately. The first manual request of the day satisfies the daily claim; additional manual requests are explicit overrides that may incur extra provider charges. Manual and automatic requests cannot overlap. Each extra attempt is archived separately, and the first learning trial for each fuel and horizon remains unchanged. If a scheduled time is missed, the integration can catch up on the next refresh that day. The last successful AI update is restored from SQLite after restarts and retained across unsuccessful attempts or disabling AI. A valid search with no qualifying news counts as successful. While AI assistance is disabled, the elapsed sensor displays Disabled regardless of saved history. While enabled, it displays Collecting data until the first successful result, then the time since the most recent success. Its display updates locally without additional AI or market requests.

AI research is shared across the selected fuels, with events screened for gasoline or diesel relevance. Tavily and provider-native search comparisons are learned separately; existing historical data is retained. AI news signals initially run in comparison-only mode. Each fuel and forecast horizon needs at least 12 meaningful paired outcomes, with consistent improvement of at least 5% in mean absolute error across training and validation comparisons and no reduction in directional accuracy, before AI can influence the published forecast. The applied adjustment is limited to $0.05/gal. Adjusted forecasts remain provisional until separately calibrated.

Tavily receives market-search queries containing the selected fuel products, metro, state and petroleum region. The AI receives the location, date, fuel products and screened excerpts, not API credentials. Search is restricted to approved official and news publishers, with at most 15 unique dated results. In Tavily mode, every accepted citation must match a retrieved article, and the report uses Tavily's estimated publication/update date. Excerpts and dates can be inaccurate; the full articles and the AI's interpretation are not independently verified. If no qualifying articles are found, no AI model request is made. Provider-native search is screened by publisher and reported date but does not independently retrieve citations. Failed or unsuitable reports fall back to the statistical forecast. All configured agents must have Home Assistant control tools disabled.

### Historical data and learning

The integration stores data in its own SQLite 3 database:

```
/config/gas_price_forecast/gas_price_forecast.db
```

This database is independent of Home Assistant Recorder, so Recorder's retention settings do not limit the integration's archived learning data. Routine saves write only changed observations and forecasts, including across calendar days. If a temporary disk or SQLite write error occurs, current prices and forecasts remain available; the Data source status sensor reports the storage warning under its history storage attributes, and the next poll retries persistence.

| Archived information | Retention |
| --- | --- |
| Selected fuel-grade price observations and daily price changes | Indefinite |
| Issued forecasts, model details and completed forecast outcomes | Indefinite |
| AI research and paired forecast-learning outcomes | Indefinite |
| Market and supplemental indicator observations | Five years |

Forecast calculations use a bounded working history of up to 450 days; the entire archive is not loaded for prediction. Missing observations are not interpolated as actual prices. The **Database size** diagnostic sensor reports the total size shared by all configured locations.

Historical data survives ordinary restarts, reloads and HACS updates. The SQLite schema upgrade automatically preserves existing regular-grade price, forecast and AI-learning records. Deselected grades stop updating and their entities are removed, but their archived history is retained so it can be reused if the grade is selected again. Data deleted by earlier regular-only versions cannot be recovered from the current database.

**Removing a location:** Deleting a configured integration entry removes its saved records. Removing the last location also deletes the integration's database and associated files. Remove entries through Home Assistant before uninstalling the code through HACS. Home Assistant Recorder history and existing backups are not purged.

### Use with automations

Create a Home Assistant automation that triggers when **Expected Change** becomes Increase or Decrease. You can send a notification, check the expected increase amount or use the forecast's `provisional` attribute as a template condition. No notifications are sent automatically unless you configure an automation.

## Troubleshooting

Start with the **Data source status** sensor under **Developer Tools → States**. Useful attributes include:

- `retail_date` and `retail_warning` — latest AAA publication and retail-source issues.
- `market_states` and `market_errors` — status and sanitized errors for each enabled market source.
- `market_sources` and `market_observations` — active data sources and observation dates.
- `forecast_mode` and `forecast_modes` — overall and per-fuel modes indicating how available data is being used.
- `eia_connection_test` — result of the diagnostic button, when used.
- `history_storage` and `ai_news` — archived record counts and optional AI analysis status.

### Common issues

| Symptom | What to check |
| --- | --- |
| Integration does not appear after installing | Verify the HACS repository type is Integration, confirm the files were downloaded, and restart Home Assistant. |
| AAA fuel price is unavailable | Check internet access, the configured location and AAA publication date. Retail observations more than one day old are considered stale. If AAA does not publish a selected grade for an area, that grade is unavailable without blocking the others. |
| Market data unavailable / `market_data_unavailable` | Read `market_errors`. AAA may still work independently; a local-only forecast can remain available. |
| EIA HTTP 403 | Use the **Test EIA connection** button. Confirm the registered key and native v2 request format. An HTML denial page is not proof that the key is invalid; the request may be blocked upstream. |
| FRED timeouts or unavailable market sources | Check Home Assistant's network access, DNS and provider status. If EIA spot prices are denied, try the FRED provider with a valid free key. Regional inventory is independently sourced from EIA and can be disabled if unavailable. |
| Trading Economics data unavailable | Verify the API credentials and that the subscription includes historical commodity data. An unavailable crude oil history does not suppress an independently available gasoline history. Rate-limited requests are deferred until the next refresh. |
| Collecting data | Leave the integration installed so it can accumulate real daily price observations and completed forecast outcomes. |
| Unknown forecast value | The value cannot be determined for a reason other than insufficient history, or no applicable event is predicted. Check the forecast attributes. |
| AI agent is not listed or not eligible | Verify the supported AI Task or conversation entity has no Home Assistant control tools configured and supports the required service. Disable built-in search and external tools for Tavily; enable built-in search only for the optional provider web search method. |
| Tavily news search not configured or fails | Enter the Tavily API key in Configure. Check the key, network access and your Tavily credit balance. Under Data source status, check the AI news error detail and the configured search method. The statistical forecast remains active. |
| AI provider quota exceeded (HTTP 429) | Tavily replaces paid search grounding, not AI model requests. Disable the agent's own search in Tavily mode. Check the model's free-tier request quota, reset time and billing configuration; switch to another eligible agent if needed. |
| AI news reports an invalid AI response | Check `ai_news` / `ai_news_by_fuel` for the sanitized error detail. The AI agent may have returned empty text, an incomplete report, no evidence-analysis or live-search confirmation, or an error from the provider. Conversation agents use a compact text-record format; AI Tasks use JSON. Both are screened for the same evidence. The normal forecast remains active; use **Request AI-Assisted Update** to retry now, or wait for the next scheduled attempt. No extra AI request is made on reload. |
| Gemini Conversation agent returns empty speech | In the Google Gemini conversation agent configuration, disable recommended model settings if necessary, confirm Google Search is disabled for Tavily (enabled only for provider web search) and all Home Assistant control tools are disabled, and increase **Maximum tokens to return in response** (for example, try 8192 if supported by your model). Then press **Request AI-Assisted Update**. See the [Home Assistant Gemini documentation](https://www.home-assistant.io/integrations/google_generative_ai_conversation/#google-search). |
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
| [Tavily Search](https://docs.tavily.com/documentation/api-reference/endpoint/search) | Recent official and reputable news excerpts for AI-assisted market analysis. | Default AI news retrieval method when optional AI assistance is enabled; free registered key available. |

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

Source connections use HTTPS, an explicit approved-source hostname list, bounded response sizes and restricted redirects. Authentication and rate-limit denials defer further EIA API requests for the current poll. Trading Economics commodity identifiers and structured AI reports are validated before use. Credential-bearing API requests are limited to the corresponding authorized API hosts and do not follow redirects. API credentials are stored by Home Assistant's config-entry system, not in the integration's historical database or sensor attributes. New SQLite history files and their containing directory are created with owner-only permissions where supported; existing file permissions are preserved. Protect your Home Assistant configuration and backups accordingly.

## MIT License

Gas Price Forecast is released under the [MIT License](LICENSE). You are free to use, modify and distribute the integration, including for commercial purposes, provided the copyright notice and license are retained.

The software is provided as is, without warranty. The MIT License covers the integration's software and documentation; it does not grant rights to third-party data, websites, names or trademarks. Access to source data remains subject to the respective providers' terms.

