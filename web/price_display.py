"""Display ticks only. Never change execution prices."""
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
import httpx


def price(value, tick=None):
    if value is None:
        return '—'
    if not tick:
        return str(value)
    step = Decimal(tick)
    units = (Decimal(str(value)) / step).to_integral_value(rounding=ROUND_HALF_UP)
    return format((units * step).quantize(step), 'f')


@lru_cache(maxsize=2)
def _binance_ticks(spot):
    url = ('https://api.binance.com/api/v3/exchangeInfo' if spot else
           'https://fapi.binance.com/fapi/v1/exchangeInfo')
    response = httpx.get(url, timeout=3)
    response.raise_for_status()
    return {item['symbol']: f['tickSize'] for item in response.json()['symbols']
            for f in item['filters'] if f['filterType'] == 'PRICE_FILTER'}


def display_tick(source, symbol, frame):
    try:
        raw = None
        if source in ('binance', 'binance_spot'):
            raw = _binance_ticks(source == 'binance_spot').get(symbol.upper())
        elif source == 'mt5':
            from . import mt5_feed
            with mt5_feed._terminal_lock:
                info = mt5_feed._terminal().symbol_info(symbol)
                raw = info.trade_tick_size or info.point
        if raw:
            tick = Decimal(str(raw)).normalize()
            if tick.is_finite() and tick > 0 and tick.as_tuple().exponent >= -16:
                return format(tick, 'f')
    except Exception:
        # Metadata is optional; never prevent startup on a feed outage.
        pass
    # Estimate decimal places from actual quotes, not indicators or AI prices.
    digits = 0
    for col in ('open', 'high', 'low', 'close'):
        for v in frame[col].tail(200).dropna():
            n = Decimal(str(v))
            if n.is_finite():
                digits = max(digits, -n.normalize().as_tuple().exponent)
    return format(Decimal(1).scaleb(-min(digits, 16)), 'f')
