# Gas Price Forecast

Home Assistant custom integration • v1.0.0 • for Home Assistant 2025.1 or newer (target; see validation below).

Track AAA state or named metro-area retail gasoline prices, with optional market-driven local forecasts. No dashboard card, YAML configuration, cloud AI service, or additional Python package is required.

## Install

### Manual installation (available now)

1. Extract this archive.
2. Copy the entire `custom_components/gas_price_forecast` directory into your Home Assistant configuration directory, so that `/config/custom_components/gas_price_forecast/manifest.json` exists.
3. Restart Home Assistant.
4. Go to **Settings → Devices & services → Add integration → Gas Price Forecast**.
5. Choose a state, then an AAA area (or Statewide average), then fuel types and forecast options. Repeat to track other locations.

### HACS installation (once published)

This archive is a repository-ready source package. HACS does not install local ZIP uploads directly.

1. Create a GitHub repository, and upload the *contents* of the extracted repository folder (not the outer folder). The repository root must contain `hacs.json`, `README.md`, and `custom_components/`.
2. Before publishing, set `documentation` and `issue_tracker` in the manifest to your actual repository URLs and set the appropriate GitHub codeowner. The packaged values are intended for a potential repository named `tmcb82/gas-price-forecast`; that repository was not created or verified.
3. Commit the files and optionally create a release tagged `v1.0.0`.
4. Open HACS → menu → Custom repositories. Enter the repository URL and select **Integration**.
5. Download Gas Price Forecast, restart, and add the integration as described above.

## Configuration

All settings are native UI fields. Options can be changed from the integration's Configure button. To change state or metro, add a new instance and remove the previous one if desired. Existing location history is deleted when its configuration entry is removed.

- State and metro area: all 50 states and DC are offered; named areas are loaded from live AAA tables. If AAA lacks a specific city, use the statewide average or an offered metro.
- Fuel grades: regular, midgrade, premium, diesel (if AAA publishes that grade).
- Forecasts: enabled by default.
- Market provider: EIA (free, no API key) or Trading Economics (requires a valid subscribed key with historical commodity access).
- Wholesale gasoline: optional additional market signal.
- Regional supply: optional public EIA PADD gasoline stocks. The state maps to its petroleum defense district, not county-specific stock.
- Minimum significant price change: default $0.05/gallon.
- Polling: default six hours, configurable 3–24 hours. AAA normally publishes once daily. Market feeds may lag weekends, holidays and publication schedules.
- API key: stored in HA's configuration entry when Trading Economics is selected; do not share config-entry storage or backups publicly.

## Entities

For each selected grade:
- Gas price (USD/gal, measurement state, HA history)
- Forecast (7-day default; attributes contain all horizons)
- 1, 3, 7, 14-day predicted price
- Predicted 7-day change and trend
- First significant-change forecast date (earliest horizon crossing the threshold)
- Forecast confidence (empirical validation result, unknown during startup)
- Price increase/decrease binary sensors suitable for automations

Market sensors report oil (USD/bbl), optional gasoline (USD/gal), and regional supply (thousand barrels). Multiple config entries create separate HA devices and entity IDs. HA may choose different entity ID slugs; use the entity picker.

## Native automation

In Home Assistant, go to **Settings → Automations & scenes → Create automation → Create new automation**. Add a State trigger, select the relevant price increase expected binary sensor, and set the transition to On. Add an optional template condition (or an attribute condition via the UI) to require that its `provisional` attribute is false. Add a notification action for your mobile app and save. Repeat for the decrease sensor if desired. Notifications are opt-in; no messages are sent until you configure an automation.

The primary price sensors include AAA publication date, yesterday/week/month/year comparisons, changes, and record high when reported. Forecast attributes include the estimated change, trend, horizon, model method, training/validation sample counts, estimated interval when available, and source status.

## Forecasting and limitations

- The first forecast uses a **provisional** heuristic blending observed retail momentum and recent crude/wholesale changes. It has no numerical confidence or interval. No historical local prices are invented: only current and AAA's yesterday/week-ago comparison observations are seeded; month/year comparisons are displayed only.
- Daily observations are persisted per config entry in Home Assistant storage, retaining up to 450 calendar days. Market history is backfilled from the chosen provider, bounded to the same retention window.
- For each horizon, a regularized regression learns from historical retail changes, market changes with conservative publication lags, optional stock changes, day of week, season and recent retail price-jump patterns.
- Once sufficient matched observations exist, the model uses a chronological holdout with target-date purging and compares its mean absolute error against a no-change baseline. If the fitted model is worse, the forecast uses the persistence baseline. Confidence is the fraction of holdout residual-based outcomes matching the forecast direction; not a guaranteed calibrated probability. Estimated ranges are empirical 10th–90th residual quantiles, not guaranteed coverage.
- Forecasts are experimental. Abrupt changes, refinery outages, taxes, holiday travel, market shocks, and local competition can defeat predictions. Do not interpret estimated change timing as a guaranteed date. Longer local history (several months or more) improves the ability to evaluate local cycles but does not guarantee improved accuracy.
- Alerts may be provisional; the binary sensor attributes distinguish provisional status. For automations that need validated predictions, check the `provisional` attribute before sending a notification.
- If AAA temporarily fails, the last known observation is retained, with a warning and date; data becomes unavailable when older than one day. Market-dependent forecasts are unavailable if oil data is absent or more than 10 calendar days old. Optional market series are best-effort.
- The EIA source is official historical WTI spot data and New York Harbor regular conventional gasoline spot data, not today's futures settlement or a regional retail quote. Trading Economics uses its commodity benchmark history, which can be CFD-derived and may differ from spot/futures data.
- This integration is not affiliated with AAA, OPIS, Trading Economics or EIA. Verify source permissions and subscription terms before automated use, distribution or public release; the public availability of a webpage is not itself an authorization to collect or redistribute its data. No source access controls are bypassed.

## Sources

- AAA: https://gasprices.aaa.com/ (state query parameter, named regional tables)
- EIA WTI: https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s=RWTC&f=D
- EIA wholesale: https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s=EER_EPMRU_PF4_Y35NY_DPG&f=D
- EIA PADD 2 stocks example: https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s=WGTSTP21&f=W
- Trading Economics API: https://docs.tradingeconomics.com/markets/historical/
- Home Assistant integration data retrieval and configuration flows: https://developers.home-assistant.io/docs/integration_fetching_data/

## Validation status

- Python compile checks and standalone test suite (10 tests) passed.
- Public live AAA Ohio and California HTML and EIA WTI, New York Harbor regular gasoline, and Midwest weekly stock HTML retrieved and parsed successfully. Other states and supply regions were not exhaustively tested.
- Trading Economics parser was tested with representative API response fixtures only; no subscribed key was available for end-to-end API verification.
- Full Home Assistant installation and HACS download were **not** tested on a running HA instance. A local HA dependency installation was attempted but a native extension could not compile without Python development headers. Please treat this as an initial release and verify the config flow and sensors in your installation.

Run core tests from the repository root: `python -m unittest discover -s tests -v`.
