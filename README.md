# Gas Price Forecast

Home Assistant custom integration • v2.0.2 • for Home Assistant 2025.1 or newer (target; see validation below).

Track AAA state or named metro-area retail gasoline prices, with optional market-driven local forecasts. No dashboard card, YAML configuration, cloud AI service, or additional Python package is required.

## Install

### Manual installation (available now)

1. Download and extract the repository source archive.
2. Copy the entire `custom_components/gas_price_forecast` directory into your Home Assistant configuration directory, so that `/config/custom_components/gas_price_forecast/manifest.json` exists.
3. Restart Home Assistant.
4. Go to **Settings → Devices & services → Add integration → Gas Price Forecast**.
5. Choose a state, then an AAA area (or Statewide average), then fuel types and forecast options. Repeat to track other locations.

### HACS installation (custom repository)

1. Open HACS in Home Assistant.
2. Open the three-dot menu and choose **Custom repositories**.
3. Enter `https://github.com/tmcb82/HA-Gas-Price-Forecast` and select the **Integration** category.
4. Add the repository and download Gas Price Forecast.
5. Restart Home Assistant, then add Gas Price Forecast via **Settings → Devices & services → Add integration**.

[Open this repository in HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=tmcb82&repository=HA-Gas-Price-Forecast&category=integration)

For an existing installation, update or redownload from HACS and restart without removing the integration. Your settings and saved history remain intact.

## Configuration

All settings are native UI fields. Options can be changed from the integration's Configure button. To change state or metro, add a new instance and remove the previous one if desired. Existing location history is deleted when its configuration entry is removed.

- State and metro area: all 50 states and DC are offered; named areas are loaded from live AAA tables. If AAA lacks a specific city, use the statewide average or an offered metro.
- Fuel grades: regular, midgrade, premium, diesel (if AAA publishes that grade).
- Forecasts: enabled by default.
- Market provider: EIA (free, optional registered API key), FRED (free registered key), or Trading Economics (requires a valid subscribed key with historical commodity access).
- Wholesale gasoline: optional additional market signal.
- Regional supply: optional public EIA PADD gasoline stocks. The state maps to its petroleum defense district, not county-specific stock.
- Minimum significant price change: default $0.05/gallon.
- Polling: default six hours, configurable 3–24 hours. AAA normally publishes once daily. Market feeds may lag weekends, holidays and publication schedules.
- API keys: stored in HA's configuration entry; do not share config-entry storage or backups publicly. The optional free EIA API key is separate from the Trading Economics key.

## Entities

For each selected grade:
- Gas price (USD/gal, measurement state, HA history)
- Forecast (7-day default; attributes contain all horizons)
- 1, 3, 7, 14-day predicted price
- Predicted 7-day change and trend
- First significant-change forecast date (earliest horizon crossing the threshold)
- Forecast confidence (empirical validation result, Collecting data during startup)
- Recommended Action, Days Until Expected Increase, Expected Price Increase (one set per configured metro)
- Regular fuel: one **Expected Change** sensor (Increase, Decrease, or No Change); other selected grades retain their increase/decrease binary sensors
- Data source status diagnostic sensor (per-source state, exact sanitized error, last observation date, active provider and forecast mode)

Market sensors report oil (USD/bbl), optional gasoline (USD/gal), and regional supply (thousand barrels). Multiple config entries create separate HA devices and entity IDs. HA may choose different entity ID slugs; use the entity picker.

## Native automation

In Home Assistant, go to **Settings → Automations & scenes → Create automation → Create new automation**. Add a State trigger, select the regular fuel **Expected Change** sensor, and set the To state to **Increase** or **Decrease**. Add an optional template condition (or an attribute condition via the UI) to require that its `provisional` attribute is false. Add a notification action for your mobile app and save. For other grades, use the appropriate increase/decrease binary sensor with a transition to On. Notifications are opt-in; no messages are sent until you configure an automation.

The primary price sensors include AAA publication date, yesterday/week/month/year comparisons, changes, and record high when reported. Forecast attributes include the estimated change, trend, horizon, model method, training/validation sample counts, estimated interval when available, and source status.

## Forecasting and limitations

- The first forecast uses a **provisional** heuristic blending observed retail momentum and recent crude/wholesale changes. It has no numerical confidence or interval. No historical local prices are invented: only current and AAA's yesterday/week-ago comparison observations are seeded; month/year comparisons are displayed only.
- Daily observations are persisted per config entry in Home Assistant storage, retaining up to 450 calendar days. Market history is backfilled from the chosen provider, bounded to the same retention window.
- For each horizon, a regularized regression learns from historical retail changes, market changes with conservative publication lags, optional stock changes, day of week, season and recent retail price-jump patterns.
- Once sufficient matched observations exist, the model uses a chronological holdout with target-date purging and compares its mean absolute error against a no-change baseline. If the fitted model is worse, the forecast uses the persistence baseline. Confidence is the fraction of holdout residual-based outcomes matching the forecast direction; not a guaranteed calibrated probability. Estimated ranges are empirical 10th–90th residual quantiles, not guaranteed coverage.
- Forecasts are experimental. Abrupt changes, refinery outages, taxes, holiday travel, market shocks, and local competition can defeat predictions. Do not interpret estimated change timing as a guaranteed date. Longer local history (several months or more) improves the ability to evaluate local cycles but does not guarantee improved accuracy.
- Alerts may be provisional; the Expected Change and binary sensor attributes distinguish provisional status. For automations that need validated predictions, check the `provisional` attribute before sending a notification.
- If AAA temporarily fails, the last known observation is retained, with a warning and date; data becomes unavailable when older than one day. If oil data is missing or more than 10 calendar days old, forecasts continue as explicitly provisional: partial_market when wholesale is fresh, otherwise local_only. No missing market price is fabricated. Actual market sensors remain unavailable when their own data is missing or stale. Optional market series are fetched independently. In case of failures, missing sources are retried hourly. EIA oil and wholesale have a FRED fallback for the same EIA series; regional inventory can use the EIA weekly petroleum report.
- The EIA source is official historical WTI spot data and New York Harbor regular conventional gasoline spot data, not today's futures settlement or a regional retail quote. Trading Economics uses its commodity benchmark history, which can be CFD-derived and may differ from spot/futures data.
- This integration is not affiliated with AAA, OPIS, Trading Economics or EIA. Verify source permissions and subscription terms before automated use, distribution or public release; the public availability of a webpage is not itself an authorization to collect or redistribute its data. No source access controls are bypassed.

## Sources

- AAA: https://gasprices.aaa.com/ (state query parameter, named regional tables)
- EIA WTI: https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s=RWTC&f=D
- EIA wholesale: https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s=EER_EPMRU_PF4_Y35NY_DPG&f=D
- EIA PADD 2 stocks example: https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s=WGTSTP21&f=W
- Trading Economics API: https://docs.tradingeconomics.com/markets/historical/
- Home Assistant integration data retrieval and configuration flows: https://developers.home-assistant.io/docs/integration_fetching_data/

## v1.0.1 recovery update

If updating an existing installation, overwrite the integration directory and restart Home Assistant without removing the config entry. Entity unique IDs and the historical storage key are unchanged. Do not delete the integration entry or its storage file, as removing the entry deletes the saved local history.

If a source is still unavailable, open the **Data Source Status** entity's attributes under Developer Tools → States; they list individual source errors and observations. Also check Settings → System → Logs for Gas Price Forecast source status. Existing credentials are preserved. Forecast confidence shows Collecting data until enough observations have accumulated, and the next significant change date shows Collecting data when no significant change date is predicted due to insufficient history, or Unknown otherwise.

FRED fallback series (EIA data, retrieved via Federal Reserve Bank of St. Louis):
- https://fred.stlouisfed.org/series/DCOILWTICO
- https://fred.stlouisfed.org/series/DGASNYH

## v1.0.2: EIA HTTP 403 and FRED timeout recovery

If the market status shows EIA HTTP 403, the market data website is refusing the request. The reason for the refusal may depend on your network or the website. The official free EIA API is the recommended alternative; no subscription is necessary.

1. Register for your free individual key at https://www.eia.gov/opendata/register.php.
2. Update the integration files and restart Home Assistant. Do not remove the integration.
3. Open Gas Price Forecast → Configure and leave the market provider set to EIA.
4. Enter the key in **EIA API key (optional, free)**, not in the Trading Economics field. Save.
5. Inspect Data Source Status; successful API observations display the source as EIA API.

The key uses the official `https://api.eia.gov/v2/seriesid/` endpoint with the same WTI, New York Harbor gasoline and PADD stock series. No artificial data is substituted. With no key supplied, public EIA webpages remain the primary source and FRED remains the spot-price fallback. FRED is now limited to 450 days with a 40-second request timeout. If the regional EIA webpage returns 403, the integration does not immediately try a second page on the same website.

No authenticated EIA key was available in the development environment. The official API request format and response parsing were tested against representative fixtures, and the date-limited live FRED CSV was successfully retrieved. If the official API host is also blocked on your HA network, contact the network administrator or confirm outbound access to api.eia.gov:443; use actual source status rather than inventing a quote.

## v2.0.2: Consistent missing forecast states

All forecast and recommendation entities distinguish missing values caused by insufficient historical data (**Collecting data**) from other unknown values (**Unknown**). This includes **Days Until Expected Increase** and **Expected Price Increase** when no increase can yet be identified and history remains insufficient. Existing numeric, date, and directional forecasts are preserved, even when provisional. Numeric sensors omit the unit and numeric precision while displaying text and restore them with valid numbers. Current AAA and market price sensors retain their original source availability rules; a missing or failed source is not historical data collection. No new entities are introduced.

## v2.0.1: Next significant change date

The existing date sensor shows **Collecting data** when insufficient history prevents a significant change forecast, **Unknown** when no significant date can be determined for other reasons, and a native date when a significant change is predicted. No new sensors or entity IDs are introduced.

## v2.0.0: Adaptive multi-model forecasts

This release preserves the existing config entry, stored local AAA price observations, entity unique IDs, and HACS setup. It adds exactly three sensors when forecasts are enabled, using regular grade if selected or the first configured grade otherwise:

- **Recommended Action** — Fill Up Now, Wait, Monitor Prices, No Change Expected, or Collecting data. A fill/wait recommendation requires the first significant forecast change to be within three days, a validated model, and at least 55% empirical directional confidence. This is informational, not a guarantee. The decision reason is an attribute.
- **Days Until Expected Increase** — days until the earliest future 1-, 3-, 7-, or 14-day forecast that crosses the configured increase threshold. The target date is approximate; if no increase is predicted, the state is Collecting data when history is insufficient, or Unknown otherwise, rather than zero.
- **Expected Price Increase** — that same horizon's projected net increase in USD/gal, Collecting data or Unknown if no increase is predicted, depending on history sufficiency. The attributes identify whether it is provisional.

### Cycle analysis and multi-model evaluation

The cycle estimator uses only completed, contiguous sequences of local observed prices. It estimates typical spike size, cycle interval, days since the last spike, and daily declines. At least three completed cycles and three comparable at-risk intervals are required to estimate a conditional price-spike probability. The 1/2/3-day cycle estimates, development model weights, empirical direction probabilities, and validation metrics are attributes on the existing forecast entities, not new sensors. Diesel uses no cycle model.

Candidate models include persistence, market/local momentum, cycle estimate and ridge regression. Rolling-origin development folds select model weights using only training observations whose target date precedes the fold origin; the final chronological holdout independently evaluates those frozen weights against persistence. If the selected model underperforms persistence on the final holdout, the production forecast uses a provisional no-change baseline, without numerical confidence. Where available, additional indicators, currency-normalized spreads, conservative data-publication lags, seasonal and holiday calendar features are included. Backfilled historical market values may be revised and are not complete historical data vintages; empirical validation is not proof of future accuracy.

### Additional market indicators

Enable or disable **Use additional market indicators** in native configuration (enabled by default). The named indicators are optional and fetched at most once per calendar day, with isolated failures; no additional market sensors are created. Existing EIA and FRED keys are reused.

- Regional regular retail gasoline prices via FRED PADD series (e.g. Midwest GASREGMWW).
- PADD refinery operable-capacity utilization and refiner net finished-gasoline production, plus U.S. finished-gasoline product supplied as a national demand proxy, from EIA's public Weekly Petroleum Status Report Table 2.
- Gradual backfill via one optional registered EIA historical series request on a daily rotating schedule when history is sparse, unless the base API poll received a denial/rate limit. The public weekly report supplies current observations without a key.
- Local retail/wholesale and wholesale/crude spreads; regional retail price gap; holidays and seasonal calendar features.

These are regional and national proxies, not station-specific observations. The optional source dates, values, status and errors are attributes on the existing Data source status sensor. Core source status semantics are unchanged. No missing local or market observations are invented. Direct local daily observation history continues to accumulate; no unverified metro history is substituted.

### Live learning

HA storage records the first issued forecast per fuel, origin date and horizon. Once the exact target day's directly observed AAA price becomes available, it scores the forecast once; missing target days are never interpolated. Matured results are grouped by horizon, provider, forecast mode and threshold, with a bounded 180-day learning window and 450-day storage retention. With at least 12 comparable validated forecasts, recent candidate-model errors can adjust current weights conservatively, and observed residuals support empirical confidence. Live direction accuracy, MAE and sample counts are attributes on existing Forecast and Forecast confidence entities. No accuracy improvement is guaranteed until real local observations have been collected and evaluated.

## v1.0.9: Forecast confidence status

The existing Forecast confidence entity now shows **Collecting data** when historical observations are insufficient for the model's required training and validation split. Once sufficient history exists, it displays **Unknown** if other conditions prevent validation (such as missing market data), and a numeric percentage once validated. The confidence reason is included in forecast attributes. The percentage and unit are unchanged for valid numeric forecasts; text states carry no percentage unit. Missing forecast data is Unknown, and a failed coordinator update still reports unavailable. No confidence is invented.

## v1.0.8: Capitalized text sensor display states

Home Assistant's native state translations display Price trend as Rising, Falling or Stable and Data source status as Initializing, Connected, Partial or Market Data Unavailable. Expected Change already displays Increase, Decrease or No Change. The numeric values and the underlying trend/status keys used by automations, templates and the forecasting model remain unchanged. Custom interfaces that display raw state values rather than the HA-localized labels may still show the original lowercase keys.

## v1.0.7: Regular sensor naming

Regular-grade sensor display names no longer start with “Regular” (Gas price, Price trend, Predicted price change, Forecast confidence, 1-day price forecast, etc.). Expected Change is unchanged. The device model description is **Regular Grade Fuel Price Monitor**. Existing unique IDs remain unchanged, so existing entity IDs, history and automations are preserved. Other fuel grades retain their prefixes.

## v1.0.6: Expected Change sensor

The regular-gas increase and decrease binary sensors are replaced with one **Expected Change** enum sensor: **Increase**, **Decrease**, or **No Change**. It reports the first significant change among the 1-, 3-, 7-, and 14-day horizons, consistent with the configured threshold and next significant-change date. If all horizons are stable, it reports No Change; if the forecasts are missing, it is unavailable rather than implying stable prices. Other grades retain their existing alerts, and all other sensors remain unchanged. The two legacy regular binary sensors are removed from the entity registry on setup. Update any automations or dashboard references to those old entity IDs to use the new sensor and its text states instead.

## v1.0.5: EIA connection recovery and UI diagnostics

The EIA provider defaults to the official v2 petroleum data route rather than the legacy series-ID adapter. Both are selectable under **EIA API request format**. The registered key stays in its password field. Requests identify the project and its public issue tracker, use HTTPS, and serialize EIA API calls; after a 403 or 429, remaining EIA API requests are deferred for the current refresh. No browser impersonation, IP overrides, or external proxies are used.

After updating through HACS and restarting Home Assistant, open Gas Price Forecast → Configure. Keep your registered EIA key, choose **EIA v2 data API (recommended)**, and save. You can leave FRED selected as a primary spot source; EIA inventory remains independent. Go to the integration's device page and press **Test EIA connection**. The **Data source status** entity's `eia_connection_test` attribute shows the result of a one-observation WTI query from HA itself, without exposing the key. If the API still denies access, check EIA's published access policy or contact EIA support.

Regional inventories also have a new fallback: EIA's official Weekly Petroleum Status Report, Table 2 CSV at https://ir.eia.gov/wpsr/psw02.2.csv. This publicly published feed needs no API key and is independently fetched when the region's primary historical API/web data fails. Exact series ID, weekly frequency, units and date are validated; four-week averages are never treated as weekly observations. The fallback may contain only the latest week, with historical values accumulated by HA over time. The source is shown as **EIA weekly petroleum report**. It is not a substitute for authentic spot-price observations.

## v1.0.4: Official FRED API provider

If EIA returns an HTML HTTP 403 denial and the public FRED CSV times out:

1. Request a free FRED API key at https://fredaccount.stlouisfed.org/apikeys.
2. Update the integration through HACS and restart Home Assistant.
3. Open Gas Price Forecast → Configure, select **FRED (free API key)**, enter the key in the FRED field, and save.
4. Keep your EIA key if you want to continue attempting regional gasoline inventory. If inventory is still unavailable, turn off **Include regional gasoline stocks (EIA)**.

FRED API requests go directly to the documented https://api.stlouisfed.org/fred/series/observations endpoint for WTI and New York Harbor gasoline, which are the same EIA spot price series. EIA and FRED automatically fall back to one another for these two series if both keys are configured, respecting the selected primary provider. The public FRED CSV remains a final fallback. Regional inventories still require EIA; no substitute is fabricated. Switching providers preserves local AAA history. Trading Economics remains a separate subscription-based option rather than mixing different spot and futures series automatically.

## v1.0.3: Simplified official EIA API requests

When the API key works in a browser but Home Assistant returns HTTP 403, try this update. It uses only the key and a bounded observation count with the official series endpoint, matching the browser's successful request format. Observations are filtered locally to the retention window. The API's error response is classified using a fixed allowlist of error codes; HTML denial pages and unknown response formats are reported separately without logging the key or raw response body. The Data Source Status entity additionally shows whether an EIA key is configured. If the API still responds with an HTML denial page, access may differ between the browser and the HA host; contact the network administrator or EIA support rather than repeatedly retrying.

The user's successful WTI response was verified with the response parser, and the simplified query parameters were tested with fixtures. The updated request has not yet been verified on that Home Assistant host.

## Validation status

- Python compile checks and standalone test suite (25 tests) passed, including simulated source failures, independent fetches, fallback recovery and local-only forecasting.
- Public live AAA Ohio and California HTML and EIA WTI, New York Harbor regular gasoline, and Midwest weekly stock HTML retrieved and parsed successfully. The v1.0.1 async source client also successfully retrieved all three EIA data series and Columbus AAA prices; both FRED CSV feeds and the Midwest summary fallback were independently retrieved and parsed. Other states and supply regions were not exhaustively tested.
- Trading Economics parser was tested with representative API response fixtures only; no subscribed key was available for end-to-end API verification.
- Full Home Assistant installation and HACS download were **not** tested on a running HA instance. A local HA dependency installation was attempted but a native extension could not compile without Python development headers. Please treat this as an initial release and verify the config flow and sensors in your installation.

Run core tests from the repository root: `python -m unittest discover -s tests -v`.
