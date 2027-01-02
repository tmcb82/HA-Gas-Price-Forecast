DOMAIN = "gas_price_forecast"
STATEWIDE = "Statewide average"
STATES = dict(zip(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split(),
    "Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|District of Columbia|Florida|Georgia|Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|New Jersey|New Mexico|New York|North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|Rhode Island|South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|West Virginia|Wisconsin|Wyoming".split("|")
))
PADD = {state: region for region, states in {
    1: "CT ME MA NH RI VT DE DC MD NJ NY PA FL GA NC SC VA WV",
    2: "IL IN IA KS KY MI MN MO NE ND OH OK SD TN WI",
    3: "AL AR LA MS NM TX",
    4: "CO ID MT UT WY",
    5: "AK AZ CA HI NV OR WA",
}.items() for state in states.split()}
FUELS = {"regular":"Regular","midgrade":"Mid-Grade","premium":"Premium","diesel":"Diesel"}
GASOLINE_FUELS = ("regular","midgrade","premium")


def selected_fuels(config):
    """Canonical, stable order; old configuration entries default to regular."""
    values=config.get("fuels",["regular"])
    if not isinstance(values,(list,tuple,set)):
        return ("regular",)
    return tuple(fuel for fuel in FUELS if fuel in values) or ("regular",)


HORIZONS = (1, 3, 7, 14)
ADVANCED_MARKET_KINDS = ("regional_price","refinery_utilization","gasoline_production","gasoline_demand")
TREND_STATES = ("rising", "falling", "stable", "collecting_data")
SOURCE_STATUS_STATES = ("initializing", "connected", "partial", "market_data_unavailable")
DEFAULTS = {"fuels": ["regular"], "forecast": True, "provider": "eia", "api_key": "", "eia_api_key": "", "eia_route": "native", "fred_api_key": "", "wholesale": True, "regional": True, "advanced_market": True, "threshold": 0.05, "refresh_hours": 6, "ai_enabled": False, "ai_agent": "none", "ai_search_method": "tavily", "tavily_api_key": "", "ai_time": "12:30:00"}
