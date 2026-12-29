import hashlib
import io
import logging
import re
import shutil
import subprocess
import tempfile
from http.client import HTTPException
from pathlib import Path

from PIL import Image, ImageCms, ImageOps

from . import config
from .canister import fetch

DIRECTORY = "images"
FORMATS = ("PNG", "JPEG", "GIF")
JPEG_QUALITY = 90
OPTIMISER = "image_optim"
OPTIMISER_OPTIONS = ("--allow-lossy", "--no-progress", "--no-svgo", "--no-pngout")
CACHED_FILE = re.compile(r"\d+x\d+/[0-9a-f]{16}\.(jpg|png)")

log = logging.getLogger(__name__)


class ImageError(Exception):
    pass


def decode(data: bytes) -> Image.Image:
    with Image.open(io.BytesIO(data), formats=FORMATS) as source:
        image = ImageOps.exif_transpose(source).convert("RGBA")
        profile = source.info.get("icc_profile")
    if profile:
        try:
            image = ImageCms.profileToProfile(
                image, io.BytesIO(profile), ImageCms.createProfile("sRGB"), outputMode="RGBA"
            )
        except ImageCms.PyCMSError as error:
            log.debug("Ignored a colour profile: %s", error)
    return image


def optimise(paths: list[Path]) -> None:
    try:
        subprocess.run(
            [OPTIMISER, *OPTIMISER_OPTIONS, *map(str, paths)],
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as error:
        raise ImageError(f"{OPTIMISER} failed: {error.stderr.strip()}") from error
    except OSError as error:
        raise ImageError(f"{OPTIMISER} didn't start: {error}") from error


class ImageCache:

    def __init__(self, output: Path) -> None:
        self._directory = output / DIRECTORY
        self._sources: dict[str, bytes | None] = {}
        self._used: set[Path] = set()
        self._new: dict[Path, bytes] = {}
        self._downloaded = 0

    def usable(self, url: str | None) -> bool:
        if not url:
            return False
        if url not in self._sources:
            self._sources[url] = self._download(url)
        return self._sources[url] is not None

    @staticmethod
    def _download(url: str) -> bytes | None:
        try:
            data = fetch(url, config.MAX_IMAGE_BYTES + 1)
        except (OSError, HTTPException, ValueError) as error:
            log.warning("Rejected image, it didn't load: %s (%s)", url, error)
            return None
        if len(data) > config.MAX_IMAGE_BYTES:
            log.warning("Rejected image, it's over %d bytes: %s", config.MAX_IMAGE_BYTES, url)
            return None
        try:
            decode(data)
        except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as error:
            log.warning("Rejected image, it isn't a valid PNG, JPEG or GIF: %s (%s)", url, error)
            return None
        return data

    def add(self, url: str, width: int, height: int) -> str:
        data = self._sources[url]
        directory = self._directory / f"{width}x{height}"
        digest = hashlib.sha256(data).hexdigest()[:16]
        path = next((p for p in self._used if p.parent == directory and p.stem == digest), None)
        if path is None:
            path = next(directory.glob(f"{digest}.*"), None)
        if path is None:
            image = decode(data)
            image.thumbnail((width, height), Image.Resampling.LANCZOS)
            resized = io.BytesIO()
            if image.getchannel("A").getextrema()[0] == 255:
                path = directory / f"{digest}.jpg"
                image.convert("RGB").save(resized, "JPEG", quality=JPEG_QUALITY, subsampling=0)
            else:
                path = directory / f"{digest}.png"
                image.save(resized, "PNG")
            self._new[path] = resized.getvalue()
            self._downloaded += len(data)
            log.debug("Resized %s to %dx%d: %s", url, *image.size, path.name)
        self._used.add(path)
        return f"{config.BASE_URL}/{path.relative_to(self._directory.parent).as_posix()}"

    def save(self) -> None:
        if self._new:
            self._optimise_new()
        log.info("Reused %d cached images", len(self._used) - len(self._new))
        for path in self._directory.glob("*/*"):
            name = path.relative_to(self._directory).as_posix()
            if path not in self._used and CACHED_FILE.fullmatch(name):
                path.unlink()
                log.info("Removed %s, no page uses it any more", name)

    def _optimise_new(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            files = {
                Path(temporary) / f"{number}{path.suffix}": path
                for number, path in enumerate(self._new)
            }
            for file, path in files.items():
                file.write_bytes(self._new[path])
            optimise(list(files))
            size = sum(file.stat().st_size for file in files)
            for file, path in files.items():
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(file, path)
        log.info(
            "Optimised %d new images: %d KB, from %d KB",
            len(files),
            size / 1000,
            self._downloaded / 1000,
        )
