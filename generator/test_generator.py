import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from PIL import Image, ImageCms

from . import config
from .__main__ import generate
from .canister import PLACEHOLDER_BANNERS, CanisterError, Package, fetch
from .images import ImageCache, ImageError
from .selection import SelectionError, surge

BOTH = ["iphoneos-arm", "iphoneos-arm64"]


def ids(*numbers):
    return [f"p{number}" for number in numbers]


def api_package(package_id, **overrides):
    return {
        "package_id": package_id,
        "name": package_id.title(),
        "author": f"{package_id} dev <dev@example.com>",
        "architecture": "iphoneos-arm64",
        "architectures": BOTH,
        "icon_url": f"https://example.com/{package_id}.png",
        "header_url": f"https://example.com/{package_id}.jpg",
        "downloads": 100,
        **overrides,
    }


class FakeCanister:
    
    def __init__(self, **overrides):
        self.data = [api_package(p, **overrides.get(p, {})) for p in ids(*range(40))]

    def repositories(self, rank):
        return {1: {"havoc": "Havoc", "empty": "Empty"}, 2: {"skitty": "Skitty"}}.get(rank, {})

    def packages(self, repository, repository_name, category):
        if (repository, category) != ("havoc", "tweaks"):
            return []
        return [Package.from_api(item, repository_name) for item in self.data]

    def top_downloads(self, repository, days):
        if repository != "havoc":
            return {}
        week = {f"p{i}": 1000 - i for i in range(20)} | {"some.library": 9999}
        return week if days == 7 else {k: v for k, v in week.items() if k != "p0"}

    def downloads(self, repository, package, days):
        return 1000

    def changes(self, repository, kind):
        if repository != "havoc":
            return []
        first = {"added": 20, "updated": 30}[kind]
        return [(f"2026-12-{28 - i}T00:00:00+00:00", f"p{first + i}") for i in range(10)]


class FakeImages:

    def __init__(self, usable=bool):
        self.usable = usable

    def add(self, url, width, height):
        return url

    def save(self):
        pass


def picture(size, color, format="PNG", **options):
    data = io.BytesIO()
    Image.new("RGBA" if len(color) == 4 else "RGB", size, color).save(data, format, **options)
    return data.getvalue()


class GeneratorTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name)

    def run_generator(self, api=None, image_ok=bool):
        generate(self.output, api or FakeCanister(), FakeImages(image_ok))
        return self.page("iphoneos-arm")

    def page(self, architecture):
        return json.loads((self.output / f"home-{architecture}.json").read_text("utf-8"))

    @staticmethod
    def views(view, name):
        children = view.get("properties", view).get("children", [])
        found = [view] if view.get("name") == name else []
        return found + [match for child in children for match in GeneratorTests.views(child, name)]

    def sections(self, page):
        packages = [
            button["properties"]["action"].removeprefix("nd://open-package=")
            for button in self.views(page, "Button")
        ]
        hot = config.BANNER_COUNT + config.COLUMN_COUNT
        return packages[: config.BANNER_COUNT], packages[config.BANNER_COUNT : hot], packages[hot:]

    def test_writes_one_page_per_architecture(self):
        self.run_generator()
        self.assertEqual(
            sorted(path.name for path in self.output.iterdir()),
            ["home-iphoneos-arm.json", "home-iphoneos-arm64.json"],
        )

    def test_pages_are_minified(self):
        page = self.run_generator()
        text = (self.output / "home-iphoneos-arm.json").read_text("utf-8")
        self.assertEqual(text, json.dumps(page, ensure_ascii=False, separators=(",", ":")))

    def test_heroes_take_the_banners_and_runners_up_are_hot(self):
        banners, hot, new = self.sections(self.run_generator())
        self.assertEqual(banners, ids(0, 1, 2, 3, 4, 5))
        self.assertEqual(hot, ids(6, 7, 8, 9, 10))
        self.assertEqual(new, ids(20, 21, 22, 23, 24))

    def test_every_view_has_the_properties_depictionkit_requires(self):
        required = {
            "HeadingView": {"text"},
            "ImageView": {"url", "alt_text", "image_size"},
            "Button": {"children", "action"},
            "StackView": {"children"},
            "TableView": {"elements"},
            "Separator": set(),
            "Spacer": set(),
        }

        def check(view):
            self.assertEqual(set(view), {"name", "properties"})
            self.assertLessEqual(required[view["name"]], set(view["properties"]))
            for child in view["properties"].get("children", []):
                check(child)

        page = self.run_generator()
        self.assertEqual(set(page), {"children"})
        for view in page["children"]:
            check(view)

    def test_package_rows_show_the_icon_name_author_and_repository(self):
        row = self.views(self.run_generator(), "Button")[config.BANNER_COUNT]
        self.assertEqual(
            self.views(row, "ImageView")[0]["properties"]["url"], "https://example.com/p6.png"
        )
        self.assertEqual(
            [heading["properties"]["text"] for heading in self.views(row, "HeadingView")],
            ["P6", "p6 dev · Havoc"],
        )

    def test_lists_are_columns_on_pad(self):
        page = self.run_generator()
        [columns] = [v for v in self.views(page, "StackView") if v["properties"].get("columns_on_pad")]
        titles = [
            self.views(column, "HeadingView")[0]["properties"]["text"]
            for column in columns["properties"]["children"]
        ]
        self.assertEqual(titles, ["Hot Right Now", "New Releases"])

    def test_an_odd_banner_gets_its_own_row(self):
        with mock.patch.object(config, "BANNER_COUNT", 3):
            page = self.run_generator()
            self.assertEqual(self.sections(page)[0], ids(0, 1, 2))
        rows = [view["name"] for view in page["children"] if view["name"] in ("StackView", "Button")]
        self.assertEqual(rows[:2], ["StackView", "Button"])

    def test_urls_are_escaped(self):
        page = self.run_generator(FakeCanister(p0={"header_url": "https://example.com/a b%20c.png?d=é"}))
        self.assertEqual(
            self.views(page, "ImageView")[0]["properties"]["url"],
            "https://example.com/a%20b%20c.png?d=%C3%A9",
        )

    def test_only_heroes_require_a_banner(self):
        placeholder = next(iter(PLACEHOLDER_BANNERS))
        api = FakeCanister(
            p0={"header_url": None},
            p1={"header_url": placeholder},
            p20={"header_url": None},
        )
        banners, hot, new = self.sections(self.run_generator(api))
        self.assertEqual(banners, ids(2, 3, 4, 5, 6, 7))
        self.assertEqual(hot, ids(0, 1, 8, 9, 10))
        self.assertEqual(new, ids(20, 21, 22, 23, 24))

    def test_updates_top_up_new_releases(self):
        api = FakeCanister(**{p: {"icon_url": None} for p in ids(*range(22, 30))})
        _, _, new = self.sections(self.run_generator(api))
        self.assertEqual(new, ids(20, 21, 30, 31, 32))

    def test_rank_two_repositories_count_but_rank_one_copies_win(self):
        class TwoRepositories(FakeCanister):
            def packages(self, repository, repository_name, category):
                if (repository, category) == ("skitty", "tweaks"):
                    extra = [api_package("p5"), api_package("extra")]
                    return [Package.from_api(item, repository_name) for item in extra]
                return super().packages(repository, repository_name, category)

            def top_downloads(self, repository, days):
                if repository == "skitty":
                    return {"p5": 5000, "extra": 4000}
                return super().top_downloads(repository, days)

        buttons = self.views(self.run_generator(TwoRepositories()), "Button")[:3]
        self.assertEqual(
            [
                [heading["properties"]["text"] for heading in self.views(button, "HeadingView")]
                for button in buttons
            ],
            [["P5", "Havoc"], ["Extra", "Skitty"], ["P0", "Havoc"]],
        )

    def test_packages_must_support_the_pages_architecture(self):
        self.run_generator(FakeCanister(p0={"architectures": ["iphoneos-arm64"]}))
        self.assertNotIn("p0", self.sections(self.page("iphoneos-arm"))[0])
        self.assertIn("p0", self.sections(self.page("iphoneos-arm64"))[0])

    def test_skips_unusable_images_and_repeated_authors(self):
        api = FakeCanister(
            p0={"header_url": "https://example.com/broken.jpg", "icon_url": "file:///icon.png"},
            p2={"author": "P1 Dev"},
            p9={"icon_url": "https://example.com/broken.png"},
        )
        page = self.run_generator(api, image_ok=lambda url: bool(url) and "broken" not in url)
        banners, hot, _ = self.sections(page)
        self.assertEqual(banners, ids(1, 3, 4, 5, 6, 7))
        self.assertEqual(hot, ids(2, 8, 10, 11, 12))

    def test_failure_leaves_the_current_page_alone(self):
        self.run_generator()
        before = {p.name: p.read_text("utf-8") for p in self.output.iterdir()}

        broken = FakeCanister()
        broken.changes = lambda repository, kind: (_ for _ in ()).throw(CanisterError("down"))
        with self.assertRaises(CanisterError):
            self.run_generator(broken)
        with self.assertRaises(SelectionError):
            self.run_generator(image_ok=lambda url: False)

        self.assertEqual(before, {p.name: p.read_text("utf-8") for p in self.output.iterdir()})

    def test_logs_choices_and_why_packages_were_skipped(self):
        with self.assertLogs("generator", "DEBUG") as logs:
            self.run_generator(FakeCanister(p0={"header_url": None}))
        output = "\n".join(logs.output)
        self.assertIn("INFO:generator.selection:Loaded Havoc: ", output)
        self.assertIn("Hero banners: P1 (Havoc), P2 (Havoc)", output)
        self.assertIn("Hero banners: skipped P0, no usable banner", output)

    def test_logs_retries(self):
        responses = [urllib.error.URLError("reset"), io.BytesIO(b"ok")]
        with (
            mock.patch("urllib.request.urlopen", side_effect=responses),
            mock.patch("time.sleep"),
            self.assertLogs("generator", "WARNING") as logs,
        ):
            self.assertEqual(fetch("https://example.com"), b"ok")
        self.assertIn("Attempt 1 of 4 failed, retrying in 2s", logs.output[0])

    def test_surge_favours_growth_over_volume(self):
        self.assertGreater(surge(week=3000, month=4000), surge(week=5000, month=21000))
        self.assertEqual(surge(week=500, month=499), 500)


class ImageCacheTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name)
        self.sources = {}
        self.optimised = []
        for name, replacement in (
            ("fetch", lambda url, limit: self.sources[url][:limit]),
            ("optimise", self.optimised.extend),
        ):
            patch = mock.patch(f"generator.images.{name}", side_effect=replacement)
            patch.start()
            self.addCleanup(patch.stop)

    def save(self, *images):
        cache = ImageCache(self.output)
        urls = []
        for url, width, height in images:
            self.assertTrue(cache.usable(url))
            urls.append(cache.add(url, width, height))
        cache.save()
        return urls

    def open(self, url):
        with Image.open(self.output / url.removeprefix(f"{config.BASE_URL}/")) as image:
            image.load()
            return image

    def files(self):
        return {p.relative_to(self.output).as_posix() for p in self.output.rglob("*") if p.is_file()}

    def test_shrinks_images_to_fit_but_never_enlarges_them(self):
        self.sources = {
            "wide": picture((3000, 1000), (255, 0, 0)),
            "small": picture((100, 50), (255, 0, 0)),
        }
        wide, small = self.save(("wide", 1280, 720), ("small", 1280, 720))
        self.assertEqual(self.open(wide).size, (1280, 427))
        self.assertEqual(self.open(small).size, (100, 50))

    def test_only_transparent_images_stay_png(self):
        self.sources = {
            "opaque": picture((400, 400), (255, 0, 0, 255)),
            "clear": picture((400, 400), (255, 0, 0, 128)),
        }
        opaque, clear = self.save(("opaque", 180, 180), ("clear", 180, 180))
        self.assertRegex(opaque, r"^https://sileo\.github\.io/sileo-dynamic-home/images/180x180/\w{16}\.jpg$")
        self.assertRegex(clear, r"/images/180x180/\w{16}\.png$")
        self.assertEqual(self.open(opaque).format, "JPEG")
        self.assertEqual(self.open(clear).getpixel((90, 90)), (255, 0, 0, 128))

    def test_ignores_unusable_colour_profiles(self):
        lab = ImageCms.ImageCmsProfile(ImageCms.createProfile("LAB")).tobytes()
        self.sources = {"bad profile": picture((10, 10), (255, 0, 0), icc_profile=lab)}
        [url] = self.save(("bad profile", 180, 180))
        red, green, blue = self.open(url).getpixel((5, 5))
        self.assertGreater(red, 250)
        self.assertLess(max(green, blue), 5)

    def test_only_optimises_images_that_are_new_or_changed(self):
        self.sources = {"a": picture((9, 9), (255, 0, 0)), "b": picture((9, 9), (0, 255, 0))}
        images = [("a", 180, 180), ("b", 180, 180)]
        first = self.save(*images)
        self.assertEqual(len(self.optimised), 2)
        self.assertEqual(self.save(*images), first)
        self.assertEqual(len(self.optimised), 2)
        self.sources["b"] = picture((9, 9), (0, 0, 255))
        second = self.save(*images)
        self.assertEqual(len(self.optimised), 3)
        self.assertEqual(second[0], first[0])
        self.assertNotEqual(second[1], first[1])

    def test_identical_images_share_a_file(self):
        self.sources = dict.fromkeys(("a", "b"), picture((9, 9), (255, 0, 0)))
        first, second = self.save(("a", 180, 180), ("b", 180, 180))
        self.assertEqual(first, second)
        self.assertEqual(len(self.optimised), 1)

    def test_removes_only_its_own_unused_images(self):
        self.sources = {"a": picture((9, 9), (255, 0, 0)), "b": picture((9, 9), (0, 255, 0))}
        self.save(("a", 180, 180))
        for name in ("images/photo.jpg", "images/180x180/photo.jpg"):
            (self.output / name).write_bytes(b"")
        [url] = self.save(("b", 180, 180))
        self.assertEqual(
            self.files(),
            {"images/photo.jpg", "images/180x180/photo.jpg", url.removeprefix(f"{config.BASE_URL}/")},
        )

    def test_a_failed_optimisation_changes_nothing(self):
        self.sources = {"a": picture((9, 9), (255, 0, 0)), "b": picture((9, 9), (0, 255, 0))}
        self.save(("a", 180, 180))
        before = self.files()
        with (
            mock.patch("generator.images.optimise", side_effect=ImageError("broken")),
            self.assertRaises(ImageError),
        ):
            self.save(("b", 180, 180))
        self.assertEqual(self.files(), before)

    def test_rejects_broken_and_oversized_images(self):
        whole = picture((300, 300), (255, 0, 0), "JPEG")
        self.sources = {"html": b"<html>", "cut off": whole[:-200], "huge": whole}
        cache = ImageCache(self.output)
        with (
            mock.patch.object(config, "MAX_IMAGE_BYTES", len(whole) - 1),
            self.assertLogs("generator", "WARNING") as logs,
        ):
            self.assertFalse(any(map(cache.usable, [*self.sources, "", None])))
        self.assertIn("isn't a valid PNG, JPEG or GIF: html", logs.output[0])
        self.assertIn("isn't a valid PNG, JPEG or GIF: cut off", logs.output[1])
        self.assertIn("over", logs.output[2])


if __name__ == "__main__":
    unittest.main()
