import logging
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from . import config
from .canister import Canister, Package

WORKERS = 6

log = logging.getLogger(__name__)


class SelectionError(Exception):
    pass


@dataclass(frozen=True)
class Selection:
    banners: list[Package]
    hot: list[Package]
    new: list[Package]


@dataclass(frozen=True)
class Repository:
    packages: list[Package]
    week: dict[str, int]
    month: dict[str, int]
    added: list[tuple[str, str]]
    updated: list[tuple[str, str]]


@dataclass(frozen=True)
class Candidates:
    packages: dict[str, Package]
    trending: list[str]
    new: list[str]


def surge(week: int, month: int) -> float:
    return week - max(month - week, 0) * 7 / 23


def load_repository(api: Canister, slug: str, name: str) -> Repository:
    packages = [
        package
        for category in config.CATEGORIES
        for package in api.packages(slug, name, category)
        if package.id not in config.BLOCKED_PACKAGES
    ]
    known = {package.id for package in packages}
    week = {i: count for i, count in api.top_downloads(slug, 7).items() if i in known}
    month = api.top_downloads(slug, 30)
    repository = Repository(
        packages=packages,
        week=week,
        month={i: month[i] if i in month else api.downloads(slug, i, 30) for i in week},
        added=api.changes(slug, "added"),
        updated=api.changes(slug, "updated"),
    )
    log.info(
        "Loaded %s: %d packages, %d trending, %d added, %d updated",
        name,
        len(packages),
        len(week),
        len(repository.added),
        len(repository.updated),
    )
    return repository


def load_candidates(api: Canister) -> Candidates:
    sources = [
        source for rank in config.REPOSITORY_RANKS for source in api.repositories(rank).items()
    ]
    log.info(
        "Found %d repositories ranked %s",
        len(sources),
        " or ".join(map(str, config.REPOSITORY_RANKS)),
    )
    with ThreadPoolExecutor(WORKERS) as executor:
        repositories = list(executor.map(lambda source: load_repository(api, *source), sources))

    packages: dict[str, Package] = {}
    week: Counter[str] = Counter()
    month: Counter[str] = Counter()
    for repository in repositories:
        for package in repository.packages:
            packages.setdefault(package.id, package)
        week.update(repository.week)
        month.update(repository.month)

    added = sorted((change for r in repositories for change in r.added), reverse=True)
    updated = sorted((change for r in repositories for change in r.updated), reverse=True)
    candidates = Candidates(
        packages=packages,
        trending=sorted(week, key=lambda i: surge(week[i], month[i]), reverse=True),
        new=list(dict.fromkeys(i for _, i in added + updated if i in packages)),
    )
    log.info(
        "Found %d packages: %d trending, %d new or updated",
        len(packages),
        len(candidates.trending),
        len(candidates.new),
    )
    for position, i in enumerate(candidates.trending, 1):
        log.debug(
            "Trending %d: %s, %+.0f on its usual week (7 days: %d, 30 days: %d)",
            position,
            packages[i].name,
            surge(week[i], month[i]),
            week[i],
            month[i],
        )
    return candidates


def select(
    candidates: Candidates, architecture: str, image_ok: Callable[[str | None], bool]
) -> Selection:
    used: set[str] = set()

    def pick(section: str, ordered: list[str], count: int, image: str) -> list[Package]:
        chosen: list[Package] = []
        authors: set[str] = set()
        for package in map(candidates.packages.__getitem__, ordered):
            author = package.author.casefold()
            if architecture not in package.architectures:
                reason = f"no {architecture} build"
            elif package.id in used:
                reason = "already on the page"
            elif author in authors:
                reason = f"{package.author} is already in this section"
            elif not image_ok(getattr(package, image)):
                reason = f"no usable {image}"
            else:
                reason = None
            if reason:
                log.debug("%s: skipped %s, %s", section, package.name, reason)
                continue
            chosen.append(package)
            authors.add(author)
            used.add(package.id)
            if len(chosen) == count:
                log.info("%s: %s", section, ", ".join(f"{p.name} ({p.repository_name})" for p in chosen))
                return chosen
        raise SelectionError(f"only {len(chosen)} of {count} packages for {section} ({architecture})")

    return Selection(
        banners=pick("Hero banners", candidates.trending, config.BANNER_COUNT, "banner"),
        hot=pick("Hot Right Now", candidates.trending, config.COLUMN_COUNT, "icon"),
        new=pick("New Releases", candidates.new, config.COLUMN_COUNT, "icon"),
    )
