"""Fetch only public BNB prices and trading filters for an injected snapshot type."""
from decimal import Decimal as D
import json
from urllib.request import urlopen


def _read(host, endpoint):
    with urlopen("https://" + host + ".binance.com/" + endpoint, timeout=6) as response:
        return json.load(response)


def public_market(market_type):
    """Construct a snapshot from public data without importing the strategy or broker."""
    metadata = _read("fapi", "fapi/v1/exchangeInfo")
    symbol = next(item for item in metadata["symbols"]
                  if item["symbol"] == "BNBUSDT" and item["status"] == "TRADING")
    filters = {item["filterType"]: item for item in symbol["filters"]}
    lots = [filters["LOT_SIZE"], filters["MARKET_LOT_SIZE"]]
    step = max(D(item["stepSize"]) for item in lots)
    if any(D(item["stepSize"]) and step % D(item["stepSize"]) for item in lots):
        raise ValueError("incompatible market lots")
    pairs = _read("fapi", "fapi/v1/convert/exchangeInfo?fromAsset=USDT&toAsset=BNB")
    pair = next(item for item in pairs
                if item["fromAsset"] == "USDT" and item["toAsset"] == "BNB")
    spot = _read("api", "api/v3/ticker/bookTicker?symbol=BNBUSDT")
    future = _read("fapi", "fapi/v1/premiumIndex?symbol=BNBUSDT")
    if future["symbol"] != symbol["symbol"] or spot["symbol"] != symbol["symbol"]:
        raise ValueError("pair")
    return market_type(
        D(spot["askPrice"]), D(future["markPrice"]), D(future["indexPrice"]), step,
        max(D(item["minQty"]) for item in lots), D(filters["MIN_NOTIONAL"]["notional"]),
        min(D(item["maxQty"]) for item in lots), D(pair["fromAssetMinAmount"]),
        D(pair["toAssetMinAmount"]), D(pair["toAssetMaxAmount"]), D(pair["fromAssetMaxAmount"]),
        int(future["time"]) // 1000,
    )
