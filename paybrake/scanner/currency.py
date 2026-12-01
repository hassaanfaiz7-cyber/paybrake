"""Currency conversion for the price-ratio check (Part L). Reference prices are in USD.

Rates: open.er-api.com (ExchangeRate-API's free open-access endpoint: no key, updated daily, includes PKR),
with the fawazahmed0 currency-api (free, no key, served from jsDelivr) as a fallback. Rates are fetched
through safe_get and cached for a day. If no rate is available, the caller skips only the price-ratio check.
"""
import json
import logging
import re
import threading
import time

from paybrake.scanner.fetch import FetchError, safe_get

log = logging.getLogger(__name__)

PRIMARY_URL = "https://open.er-api.com/v6/latest/USD"
FALLBACK_URL = "https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@latest/v1/currencies/usd.json"
CACHE_S = 24 * 3600
CODE = re.compile(r"^[A-Z]{3}$")
# Reference prices are US market prices. They are only meaningful where prices are at a similar level:
# converted PKR prices of legit Pakistani stores looked 75-82 % "below the usual price" (Part L dev run 0).
# Other currencies skip the price-ratio check, with a visible reason.
COMPARABLE = {"USD", "EUR", "GBP", "CAD", "AUD", "NZD", "CHF", "DKK", "SEK", "NOK"}

_rates: dict[str, float] | None = None
_rates_at = 0.0
_lock = threading.Lock()


def _primary() -> dict[str, float]:
    data = json.loads(safe_get(PRIMARY_URL).content)
    if data.get("result") != "success":
        raise ValueError("rate source answered without success")
    return {k.upper(): float(v) for k, v in data["rates"].items()}


def _fallback() -> dict[str, float]:
    data = json.loads(safe_get(FALLBACK_URL).content)
    return {k.upper(): float(v) for k, v in data["usd"].items() if isinstance(v, (int, float))}


def usd_rates() -> dict[str, float] | None:
    """Units of each currency per 1 USD, or None if no source answered. Cached for a day."""
    global _rates, _rates_at
    with _lock:
        if _rates is not None and time.monotonic() - _rates_at < CACHE_S:
            return _rates
        for source in (_primary, _fallback):
            try:
                rates = source()
                if rates.get("PKR") and rates.get("EUR"):
                    _rates, _rates_at = rates, time.monotonic()
                    return _rates
            except (FetchError, ValueError, KeyError, TypeError) as e:
                log.warning("exchange rates from %s failed: %r", source.__name__, e)
        return _rates  # a stale table (older than a day) beats none; None if never loaded


def normalize(code: str | None) -> str:
    return (code or "USD").strip().upper()


def comparable(code: str | None) -> bool:
    """True if US reference prices are a fair yardstick for prices in this currency's market."""
    return normalize(code) in COMPARABLE


def to_usd(amount: float, code: str | None) -> float | None:
    """amount in USD, or None if the currency is unknown or no rates are available."""
    code = normalize(code)
    if code == "USD":
        return float(amount)
    if not CODE.match(code):
        return None
    rates = usd_rates()
    rate = (rates or {}).get(code)
    if not rate or rate <= 0:
        return None
    return float(amount) / rate


def clear_cache() -> None:
    global _rates, _rates_at
    with _lock:
        _rates, _rates_at = None, 0.0
