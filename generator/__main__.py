import argparse
import json
import logging
import os
import shutil
import sys
import time
from pathlib import Path

from . import config, layout
from .canister import Canister, CanisterError
from .images import OPTIMISER, ImageCache, ImageError
from .selection import SelectionError, load_candidates, select

API_KEY = "CANISTER_API_KEY"

log = logging.getLogger(__name__)


def generate(output: Path, api, images) -> None:
    candidates = load_candidates(api)

    files: dict[Path, str] = {}
    for architecture in config.ARCHITECTURES:
        path = output / f"home-{architecture}.json"
        log.info("Choosing packages for %s", path.name)
        page = layout.render(select(candidates, architecture, images.usable), images.add)
        files[path] = json.dumps(page, ensure_ascii=False, separators=(",", ":"))

    images.save()
    for path, text in files.items():
        changed = not path.exists() or path.read_text("utf-8") != text
        path.write_text(text, "utf-8")
        log.info("Wrote %s (%s)", path, "changed" if changed else "no changes")


def main() -> int:
    parser = argparse.ArgumentParser(prog="generator", description="Generate Sileo's featured page.")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "site",
        help="directory for the home-*.json files and images (default: site in the repository)",
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="also log every request and skipped package"
    )
    args = parser.parse_args()
    output = args.output
    if not shutil.which(OPTIMISER):
        parser.error(f"{OPTIMISER} is missing, run: gem install image_optim image_optim_pack logger")

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    started = time.monotonic()
    output.mkdir(parents=True, exist_ok=True)
    log.info("Generating the featured page in %s", output)
    try:
        api = Canister(os.environ.get(API_KEY, "").strip())
        generate(output, api, ImageCache(output))
    except (CanisterError, ImageError, SelectionError) as error:
        log.error("Stopped after %.0fs, nothing was written: %s", time.monotonic() - started, error)
        return 1
    log.info("Finished in %.0fs", time.monotonic() - started)
    return 0


if __name__ == "__main__":
    sys.exit(main())
