"""
Base Scraper
------------
Shared HTTP plumbing for all source-specific scrapers:
- User-Agent rotation
- Polite randomized rate limiting
- Retry with exponential backoff
- Consistent logging

Source-specific scrapers (yapo_scraper, chileautos_scraper) inherit from this.
"""

import time
import random
import logging
from typing import Optional

import requests


USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:124.0) Gecko/20100101 Firefox/124.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36 Edg/121.0.0.0",
]

DEFAULT_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "es-CL,es;q=0.9,en;q=0.8",
    "Accept-Encoding": "gzip, deflate",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
}


class BaseScraper:

    def __init__(
        self,
        rate_limit_min: float = 1.5,
        rate_limit_max: float = 3.5,
        max_retries: int = 3,
        timeout: int = 20,
    ):
        self.rate_limit_min = rate_limit_min
        self.rate_limit_max = rate_limit_max
        self.max_retries = max_retries
        self.timeout = timeout
        self.session = requests.Session()
        self.logger = logging.getLogger(self.__class__.__name__)

    def _random_headers(self) -> dict:
        headers = dict(DEFAULT_HEADERS)
        headers["User-Agent"] = random.choice(USER_AGENTS)
        return headers

    def _sleep(self):
        delay = random.uniform(self.rate_limit_min, self.rate_limit_max)
        time.sleep(delay)

    def get(self, url: str, **kwargs) -> Optional[requests.Response]:
        """
        Fetch a URL with rate limiting, rotating UA, and retry/backoff.
        Returns Response on success, None on final failure.
        """
        for attempt in range(1, self.max_retries + 1):
            try:
                self._sleep()
                headers = self._random_headers()
                response = self.session.get(
                    url,
                    headers=headers,
                    timeout=self.timeout,
                    **kwargs,
                )

                if response.status_code == 200:
                    return response

                if response.status_code in (429, 503):
                    backoff = 2 ** attempt + random.uniform(0, 1)
                    self.logger.warning(
                        f"Rate-limited ({response.status_code}) on {url}. "
                        f"Backing off {backoff:.1f}s (attempt {attempt}/{self.max_retries})"
                    )
                    time.sleep(backoff)
                    continue

                self.logger.warning(
                    f"HTTP {response.status_code} on {url} (attempt {attempt}/{self.max_retries})"
                )

            except requests.RequestException as e:
                self.logger.warning(
                    f"Request error on {url}: {e} (attempt {attempt}/{self.max_retries})"
                )
                time.sleep(2 ** attempt)

        self.logger.error(f"Giving up on {url} after {self.max_retries} attempts")
        return None
