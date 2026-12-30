import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from . import config
from .canister import Canister, Package

WORKERS = 6
SMOOTHING = 100
SHORTLIST = 100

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
    trending: dict[str, tuple[int, int]]
    added: list[tuple[str, str]]
    updated: list[tuple[str, str]]


@dataclass(frozen=True)
class Candidates:
    packages: dict[str, Package]
    trending: list[str]
    new: list[str]


def growth(week: int, previous: int) -> float:
    return (week + SMOOTHING) / (previous + SMOOTHING)


def load_repository(api: Canister, slug: str, name: str) -> Repository:
    packages = [
        package
        for category in config.CATEGORIES
        for package in api.packages(slug, name, category)
        if package.id not in config.BLOCKED_PACKAGES
    ]
    known = {package.id for package in packages}
    repository = Repository(
        packages=packages,
        trending={i: counts for i, counts in api.trending(slug).items() if i in known},
        added=api.changes(slug, "added"),
        updated=api.changes(slug, "updated"),
    )
    log.info(
        "Loaded %s: %d packages, %d trending, %d added, %d updated",
        name,
        len(packages),
        len(repository.trending),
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
    fastest: dict[str, float] = {}
    for repository in repositories:
        for package in repository.packages:
            packages.setdefault(package.id, package)
        for i, counts in repository.trending.items():
            fastest[i] = max(growth(*counts), fastest.get(i, 0))

    ranked = sorted(fastest, key=fastest.__getitem__, reverse=True)
    shortlist = ranked[:SHORTLIST]
    with ThreadPoolExecutor(WORKERS) as executor:
        downloads = dict(zip(shortlist, executor.map(api.downloads, shortlist)))
    shortlist.sort(key=lambda i: growth(*downloads[i]), reverse=True)

    added = sorted((change for r in repositories for change in r.added), reverse=True)
    updated = sorted((change for r in repositories for change in r.updated), reverse=True)
    candidates = Candidates(
        packages=packages,
        trending=shortlist + ranked[SHORTLIST:],
        new=list(dict.fromkeys(i for _, i in added + updated if i in packages)),
    )
    log.info(
        "Found %d packages: %d trending, %d new or updated",
        len(packages),
        len(candidates.trending),
        len(candidates.new),
    )
    for position, i in enumerate(shortlist, 1):
        log.debug(
            "Trending %d: %s, growth %.1f (this week: %d, last week: %d)",
            position,
            packages[i].name,
            growth(*downloads[i]),
            *downloads[i],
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
