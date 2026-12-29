import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from http.client import HTTPException

API = "https://api.canister.me/v2"
USER_AGENT = "featured-page-generator/1.0"
TIMEOUT = 30
ATTEMPTS = 4
PLACEHOLDER_BANNERS = {"https://chariz.com/img/generic-product-header.jpg"}

log = logging.getLogger(__name__)


class CanisterError(Exception):
    pass


@dataclass(frozen=True)
class Package:
    id: str
    name: str
    author: str
    repository_name: str
    icon: str
    banner: str | None
    downloads: int
    architectures: frozenset[str]

    @classmethod
    def from_api(cls, data: dict, repository_name: str) -> "Package":
        banner = _https(data.get("header_url"))
        return cls(
            id=data["package_id"],
            name=data.get("name") or data["package_id"],
            author=_person(data.get("author")) or _person(data.get("maintainer")) or repository_name,
            repository_name=repository_name,
            icon=_https(data.get("icon_url")) or "",
            banner=None if banner in PLACEHOLDER_BANNERS else banner,
            downloads=data.get("downloads") or 0,
            architectures=frozenset(data.get("architectures") or [data["architecture"]]),
        )


def _person(value: str | None) -> str:
    """'Amy While <amy@example.com>' -> 'Amy While'"""
    return re.sub(r"\s*<[^>]*>", "", value or "").strip()


def _https(url: str | None) -> str | None:
    if not url or not url.startswith("https://"):
        return None
    return urllib.parse.quote(url.strip(), safe="%/:?#[]@!$&'()*+,;=~")


def fetch(url: str, limit: int = -1) -> bytes:
    """GET a URL, retrying rate limits, server errors and dropped connections."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(1, ATTEMPTS + 1):
        started = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                data = response.read(limit)
            log.debug("GET %s (%d bytes, %.1fs)", url, len(data), time.monotonic() - started)
            return data
        except (OSError, HTTPException) as error:  # URLError, HTTPError and timeouts
            code = getattr(error, "code", None)
            permanent = code is not None and code != 429 and code < 500
            if permanent or attempt == ATTEMPTS:
                raise
            delay = 2**attempt
            log.warning(
                "Attempt %d of %d failed, retrying in %ds: %s (%s)", attempt, ATTEMPTS, delay, url, error
            )
            time.sleep(delay)
    raise AssertionError("unreachable")


class Canister:
    def _get(self, path: str, **params):
        url = f"{API}{path}?{urllib.parse.urlencode(params)}"
        try:
            return json.loads(fetch(url))["data"]
        except (OSError, HTTPException, ValueError, KeyError) as error:
            raise CanisterError(f"GET {url} failed: {error!r}") from error

    def repositories(self, rank: int) -> dict[str, str]:
        data = self._get("/jailbreak/repository/ranking", rank=rank)
        return {item["id"]: item.get("name") or item["id"] for item in data if item.get("visible", True)}

    def packages(self, repository: str, repository_name: str, category: str) -> list[Package]:
        data = self._get(
            f"/jailbreak/repository/{repository}/packages",
            latest="true",
            unique="true",
            sort="popular",
            category=category,
        )
        return [
            Package.from_api(item, repository_name)
            for item in data
            if item.get("visible", True) and not item.get("removed_at")
        ]

    def top_downloads(self, repository: str, days: int) -> dict[str, int]:
        data = self._get(
            "/stats/breakdown", by="package", repository=repository, range=f"{days}d", limit=25
        )
        return {g["key"]: g["value"] for g in data["groups"] if g["key"] not in ("other", "unknown")}

    def downloads(self, repository: str, package: str, days: int) -> int:
        data = self._get(
            "/stats/stat", metric="downloads", repository=repository, package=package, range=f"{days}d"
        )
        return data["value"]

    def changes(self, repository: str, kind: str) -> list[tuple[str, str]]:
        data = self._get("/activity/changes", repository=repository, kind=kind, limit=200)
        return [(change["recorded_at"], change["package_id"]) for change in data]
