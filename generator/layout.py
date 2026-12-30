from collections.abc import Callable

from . import config
from .canister import Package
from .selection import Selection

ICON_SIZE = 60
BANNER_WIDTH = 272
BANNER_HEIGHT = 153
SCALE = 3
SECONDARY_COLOR = {"light_theme": "#6c6c70", "dark_theme": "#aeaeb2"}

ImageURL = Callable[[str, int, int], str]


def _view(name: str, **properties) -> dict:
    return {"name": name, "properties": properties}


def _spacer(spacing: int) -> dict:
    return _view("Spacer", spacing=spacing)


def _row(*children: dict) -> dict:
    return _view("StackView", orientation="horizontal", children=list(children))


def _column(*children: dict) -> dict:
    return _view("StackView", orientation="vertical", children=list(children))


def _title(text: str) -> dict:
    return _view("HeadingView", text=text, level=2, font_weight="bold")


def _labels(title: str, subtitle: str) -> list[dict]:
    return [
        _view("HeadingView", text=title, level=3, auto_wrap=False),
        _view(
            "HeadingView",
            text=subtitle,
            level=3,
            auto_wrap=False,
            font_weight="regular",
            text_color=SECONDARY_COLOR,
        ),
    ]


def _package_button(package: Package, *children: dict) -> dict:
    return _view("Button", action=f"nd://open-package={package.id}", children=list(children))


def _hero(package: Package, image_url: ImageURL) -> dict:
    banner = _view(
        "ImageView",
        url=image_url(package.banner, BANNER_WIDTH * SCALE, BANNER_HEIGHT * SCALE),
        alt_text="",
        image_size={"width": BANNER_WIDTH, "height": BANNER_HEIGHT},
        corner_radius=10,
    )
    return _package_button(
        package, banner, _spacer(6), *_labels(package.name, package.repository_name)
    )


def _heroes(packages: list[Package], image_url: ImageURL) -> dict:
    return _view(
        "StackView",
        orientation="horizontal",
        scrolling_item_width=BANNER_WIDTH,
        children=[_hero(package, image_url) for package in packages],
    )


def _package(package: Package, image_url: ImageURL) -> dict:
    icon = _view(
        "ImageView",
        url=image_url(package.icon, ICON_SIZE * SCALE, ICON_SIZE * SCALE),
        alt_text="",
        image_size={"width": ICON_SIZE, "height": ICON_SIZE},
        corner_radius=14,
    )
    subtitle = f"{package.author} · {package.repository_name}"
    return _package_button(
        package, _spacer(8), _row(icon, _column(*_labels(package.name, subtitle))), _spacer(8)
    )


def _section(title: str, packages: list[Package], image_url: ImageURL) -> list[dict]:
    rows = [_package(packages[0], image_url)]
    for package in packages[1:]:
        rows += [_view("Separator"), _package(package, image_url)]
    return [_title(title), _spacer(4), *rows, _spacer(20)]


def _links() -> dict:
    return _view(
        "TableView",
        elements=[
            _view("TableButton", text=text, action=action) for text, action in config.LINKS.items()
        ],
    )


def render(selection: Selection, image_url: ImageURL) -> dict:
    return {
        "children": [
            _spacer(12),
            _heroes(selection.banners, image_url),
            _spacer(24),
            _view(
                "StackView",
                orientation="vertical",
                columns_on_pad=True,
                children=[
                    _column(*_section("Hot Right Now", selection.hot, image_url)),
                    _column(*_section("New Releases", selection.new, image_url)),
                ],
            ),
            _links(),
            _spacer(20),
        ]
    }
