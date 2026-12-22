"""Currency conversion helpers using ECB reference rates with local caching."""

from __future__ import annotations

import csv
import io
import json
import time
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.request import urlopen


ECB_DAILY_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml"
ECB_HISTORY_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip"

# Longest ECB publication gap is the Easter/Christmas weekend. Anything older is a hole in the
# cache, not a holiday, and must never be passed off as "previous business day".
MAX_GAP_DAYS = 6
_RETRY_SECONDS = 1800.0


def parse_ib_date(value: str | None) -> date | None:
    if not value:
        return None
    raw = value.split(";")[0].strip()
    for fmt in ("%Y%m%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


@dataclass(frozen=True)
class FxRate:
    trade_date: date
    currency: str
    eur_rate: float
    source: str


class ECBRateProvider:
    """Returns currency-to-EUR rates.

    ECB publishes rates as one EUR equals N units of foreign currency. For tax
    calculations we need one unit of foreign currency in EUR, so USD 1 becomes
    1 / ECB_USD_RATE.
    """

    _attempts: dict[str, float] = {}

    def __init__(self, cache_path: str | Path = ".cache/ecb_rates.json", offline: bool = False) -> None:
        self.cache_path = Path(cache_path)
        self.offline = offline
        self._rates: dict[str, dict[str, float]] = {}
        self._load_cache()

    def get_rate(
        self,
        currency: str,
        trade_date: date | str | None,
        fallback_fx_to_base: float | str | None = None,
    ) -> FxRate:
        currency = (currency or "EUR").upper()
        parsed_date = parse_ib_date(trade_date) if isinstance(trade_date, str) else trade_date
        if currency == "EUR":
            return FxRate(parsed_date or date.today(), currency, 1.0, "EUR base")

        if parsed_date is not None:
            if not self._covers(parsed_date):
                self._fetch_for(parsed_date)

            rate = self._rates.get(parsed_date.isoformat(), {}).get(currency)
            if rate:
                return FxRate(parsed_date, currency, 1.0 / rate, "ECB")

            nearest = self._nearest_prior_rate(currency, parsed_date)
            if nearest:
                nearest_date, ecb_rate = nearest
                return FxRate(nearest_date, currency, 1.0 / ecb_rate, "ECB previous business day")

        fallback = _to_float(fallback_fx_to_base)
        if fallback and fallback > 0:
            return FxRate(parsed_date or date.today(), currency, fallback, "IBKR fxRateToBase fallback")

        return FxRate(parsed_date or date.today(), currency, 1.0, "Missing FX rate fallback")

    def convert(
        self,
        amount: float,
        currency: str,
        trade_date: date | str | None,
        fallback_fx_to_base: float | str | None = None,
    ) -> tuple[float, FxRate]:
        fx = self.get_rate(currency, trade_date, fallback_fx_to_base)
        return amount * fx.eur_rate, fx

    def _covers(self, day: date) -> bool:
        """True when the cache answers for `day`: exact hit, or a genuine non-publication day
        (a prior rate within the gap AND a later cached date proving the series continues)."""
        key = day.isoformat()
        if key in self._rates:
            return True
        has_prior = any((day - timedelta(days=i)).isoformat() in self._rates for i in range(1, MAX_GAP_DAYS + 1))
        has_later = any((day + timedelta(days=i)).isoformat() in self._rates for i in range(1, MAX_GAP_DAYS + 1))
        return has_prior and has_later

    def _load_cache(self) -> None:
        if not self.cache_path.exists():
            return
        try:
            self._rates = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self._rates = {}

    def _save_cache(self) -> None:
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.cache_path.write_text(json.dumps(self._rates, sort_keys=True, separators=(",", ":")), encoding="utf-8")
        except OSError:
            pass

    def _fetch_for(self, day: date) -> None:
        if self.offline or day > date.today():
            return
        recent = day >= date.today() - timedelta(days=80)
        key = f"{self.cache_path}|{'90d' if recent else day.year}"
        if time.monotonic() - self._attempts.get(key, -_RETRY_SECONDS) < _RETRY_SECONDS:
            return
        self._attempts[key] = time.monotonic()
        try:
            if recent:
                self._merge_xml(_download(ECB_DAILY_URL, 8))
            else:
                self._merge_history(_download(ECB_HISTORY_URL, 25), day.year)
        except (OSError, ValueError, ET.ParseError, zipfile.BadZipFile):
            return
        self._save_cache()

    def _merge_xml(self, payload: bytes) -> None:
        namespaces = {"ecb": "http://www.ecb.int/vocabulary/2002-08-01/eurofxref"}
        for day in ET.fromstring(payload).findall(".//ecb:Cube[@time]", namespaces):
            rates = self._rates.setdefault(day.attrib["time"], {})
            for cube in day.findall("ecb:Cube", namespaces):
                currency = cube.attrib.get("currency")
                rate = _to_float(cube.attrib.get("rate"))
                if currency and rate:
                    rates[currency.upper()] = rate

    def _merge_history(self, payload: bytes, year: int) -> None:
        """Keep the requested year plus its two neighbours; the full series would bloat the cache."""
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            text = archive.read(archive.namelist()[0]).decode("utf-8")
        rows = csv.reader(io.StringIO(text))
        header = [h.strip().upper() for h in next(rows)]
        for row in rows:
            if not row or not row[0][:4].isdigit() or abs(int(row[0][:4]) - year) > 1:
                continue
            rates = self._rates.setdefault(row[0].strip(), {})
            for currency, raw in zip(header[1:], row[1:]):
                rate = _to_float(raw)
                if currency and rate:
                    rates[currency] = rate

    def _nearest_prior_rate(self, currency: str, trade_date: date) -> tuple[date, float] | None:
        for i in range(1, MAX_GAP_DAYS + 1):
            candidate = trade_date - timedelta(days=i)
            rate = self._rates.get(candidate.isoformat(), {}).get(currency)
            if rate:
                return candidate, rate
        return None

    def export_cache_csv(self, path: str | Path) -> None:
        with Path(path).open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["date", "currency", "ecb_rate_per_eur"])
            for day, rates in sorted(self._rates.items()):
                for currency, rate in sorted(rates.items()):
                    writer.writerow([day, currency, rate])


def _download(url: str, timeout: int) -> bytes:
    with urlopen(url, timeout=timeout) as response:
        return response.read()


def _to_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
