"""Benchmark-only domain fixtures.

Local benchmark stores have no real domains, so benchmark/domain_fixtures.json gives each one
a pretend domain name, domain age and SSL age. Used ONLY when AGENTGUARD_BENCHMARK=1;
otherwise benchmark_fixture() always returns None and the scanner behaves exactly as before.
"""
import json
import os
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "benchmark" / "domain_fixtures.json"
DEFAULT_BRANDS_PATH = Path(__file__).resolve().parent.parent / "benchmark" / "fictional_brands.json"


@lru_cache(maxsize=4)
def _load(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def benchmark_brands() -> dict[str, tuple[str, ...]]:
    """Fictional 'famous' brands for lookalike tests, {brand: (official domains)}.

    Empty unless AGENTGUARD_BENCHMARK=1, so the real brands list is all that's used otherwise.
    """
    if os.environ.get("AGENTGUARD_BENCHMARK") != "1":
        return {}
    data = _load(os.environ.get("AGENTGUARD_BRANDS") or str(DEFAULT_BRANDS_PATH))
    return {brand: tuple(domains) for brand, domains in data.items() if not brand.startswith("_")}


def benchmark_fixture(url: str) -> dict | None:
    """{"domain", "domain_age_days", "ssl_age_days"} for a benchmark store URL, or None."""
    if os.environ.get("AGENTGUARD_BENCHMARK") != "1":
        return None
    fixtures = _load(os.environ.get("AGENTGUARD_FIXTURES") or str(DEFAULT_PATH))
    path = urlparse(url).path
    for prefix, fixture in fixtures.items():  # keys are store path prefixes, e.g. "/store-07/"
        if path.startswith(prefix):
            return fixture
    return None
