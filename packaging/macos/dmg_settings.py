"""Finder layout of Open ScanSnap's disk image, for dmgbuild (run by package.sh
with -D app=APP -D background=TIFF): the app on the left, an arrow, the
Applications folder on the right."""

from pathlib import Path

from dmg_layout import APP_SPOT, APPLICATIONS_SPOT, ICON_SIZE, WINDOW

application = defines["app"]  # noqa: F821 - supplied by dmgbuild
files = [application]
symlinks = {"Applications": "/Applications"}
format = "ULMO"  # LZMA, the smallest; macOS 10.15 and later read it
background = defines["background"]  # noqa: F821
window_rect = ((100, 100), WINDOW)
default_view = "icon-view"
icon_size = ICON_SIZE
text_size = 14
icon_locations = {
    Path(application).name: APP_SPOT,
    "Applications": APPLICATIONS_SPOT,
}
show_status_bar = False
show_tab_view = False
show_toolbar = False
show_pathbar = False
show_sidebar = False
