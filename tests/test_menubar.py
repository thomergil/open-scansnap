"""What the menu bar shows for each scanner state."""

import importlib.util
import signal
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from offscreen import Offscreen

from openscansnap import options, sane
from openscansnap.monitor import Snapshot, State, Via
from openscansnap.options import Quality, ScanMode, ShowThrough

APPKIT = importlib.util.find_spec("AppKit") is not None


@unittest.skipUnless(APPKIT, "needs PyObjC (macOS)")
class MenuBarTest(Offscreen):
    def setUp(self):
        super().setUp()
        from openscansnap import menubar

        self.menubar = menubar

    def test_every_state_has_a_status_line(self):
        for state in State:
            with self.subTest(state=state):
                status, _ = self.menubar.describe(Snapshot(state=state))
                self.assertTrue(status)

    def test_detail_is_the_last_result_or_what_to_do(self):
        describe = self.menubar.describe
        self.assertEqual(
            describe(Snapshot(state=State.PAPER, message="Saved scan.pdf")),
            ("Ready, paper loaded", "Saved scan.pdf"),
        )
        self.assertIn("ScanSnap Home", describe(Snapshot(state=State.BUSY))[1])
        self.assertEqual(describe(Snapshot(state=State.READY))[1], "")

    def test_a_problem_comes_with_what_to_do_in_the_app(self):
        detail = self.menubar.describe(
            Snapshot(
                state=State.NOT_SET_UP,
                message="No scanner found on this Mac's networks",
            )
        )[1]
        self.assertTrue(
            detail.startswith("No scanner found on this Mac's networks. Turn")
        )
        self.assertIn("Local Network", detail)
        self.assertNotIn("python -m", detail)  # the command line's remedy
        detail = self.menubar.describe(
            Snapshot(
                state=State.BAD_CONFIGURATION, message="/x/fujitsu.conf: no wifi line"
            )
        )[1]
        self.assertIn("Delete that file", detail)

    def test_pdfs_being_made_and_one_that_failed(self):
        describe = self.menubar.describe
        self.assertEqual(
            describe(Snapshot(state=State.PAPER, making=1)),
            ("Processing… Ready to scan again.", "Ready, paper loaded"),
        )
        self.assertEqual(
            describe(Snapshot(state=State.READY, making=1, progress=(3, 13)))[0],
            "Processing 3/13… Ready to scan again.",
        )
        # a failed PDF is told while others are made, and after the next one
        for snapshot in (
            Snapshot(state=State.PAPER, making=1, failure="Cannot save"),
            Snapshot(state=State.PAPER, message="Saved b.pdf", failure="Cannot save"),
        ):
            with self.subTest(snapshot=snapshot):
                self.assertEqual(describe(snapshot)[1], "Cannot save")

    def test_scans_folder_is_shown_from_home_and_cut_short_in_the_middle(self):
        home = Path.home()
        title = self.menubar.folder_title
        self.assertEqual(title(home / "Downloads"), "~/Downloads")
        self.assertEqual(title(Path("/Volumes/Scans")), "/Volumes/Scans")
        long = home / "src" / "some-rather-long-project-name" / "scans" / "receipts"
        shown = title(long)
        self.assertEqual(len(shown), self.menubar.FOLDER_CHARS)
        self.assertTrue(shown.startswith("~/src/some-"))
        self.assertTrue(shown.endswith("…/receipts"))

    def test_a_scanner_that_cannot_be_used_says_how_to_fix_it_first(self):
        for state in (State.REFUSED, State.OFFLINE):
            with self.subTest(state=state):
                detail = self.menubar.describe(
                    Snapshot(state=state, failure="Cannot save")
                )[1]
                self.assertIn(self.menubar.HINT[state], detail)

    def quitting_bar(self, snapshot: Snapshot, keeps_changes: bool = False):
        """A stand-in MenuBar running the real quit methods, with the scanner
        at snapshot (set bar.monitor.snapshot to move on)."""
        bar_class = self.menubar.MenuBar
        reviewing = mock.Mock(updating=None)
        reviewing.has_changes.return_value = keeps_changes
        reviewing.discard_changes.return_value = False
        bar = SimpleNamespace(
            status_line=mock.Mock(),
            item=object(),
            window=mock.Mock(),
            review_window=reviewing,
            monitor=mock.Mock(snapshot=snapshot),
            quit_state=self.menubar.QuitState.RUNNING,
            reply_when_done=False,
        )
        bar.quit_if_signalled = lambda: bar_class.quit_if_signalled(bar)
        bar.begin_quitting = lambda: bar_class.begin_quitting(bar)
        bar.finish_quitting = lambda s: bar_class.finish_quitting(bar, s)
        bar.refresh_ = lambda timer: bar_class.refresh_(bar, timer)
        bar.quit_ = lambda sender: bar_class.quit_(bar, sender)
        bar.ask = lambda: bar_class.applicationShouldTerminate_(bar, None)
        return bar

    def quitting(self):
        """AppKit's application and status bar, mocked: the application. The
        signal handlers a quit installs are undone after the test."""
        for each in self.menubar.sane.QUIT_SIGNALS:
            self.addCleanup(signal.signal, each, signal.getsignal(each))
        self.addCleanup(setattr, self.menubar, "signalled", None)
        app = mock.patch.object(self.menubar, "NSApplication")
        for other in (
            mock.patch.object(self.menubar, "NSStatusBar"),
            mock.patch.object(self.menubar, "tell"),
        ):
            other.start()
            self.addCleanup(other.stop)
        self.addCleanup(app.stop)
        return app.start().sharedApplication.return_value

    def test_signals_before_the_quit_begins_ask_to_quit_once(self):
        app = self.quitting()
        bar = self.quitting_bar(Snapshot(state=State.READY, making=1))
        self.menubar.quit_on_signals()
        signal.raise_signal(signal.SIGTERM)
        signal.raise_signal(signal.SIGHUP)
        bar.quit_if_signalled()
        bar.quit_if_signalled()
        # in the timer's own call it would wait for the timer, forever
        app.terminate_.assert_not_called()
        later = app.performSelector_withObject_afterDelay_inModes_
        later.assert_called_once()
        self.assertEqual(later.call_args.args[0], "terminate:")
        self.assertIn(self.menubar.NSRunLoopCommonModes, later.call_args.args[3])
        bar.ask()
        bar.monitor.stop.assert_called_once()  # the scanner is let go

    def test_a_quit_kept_for_review_can_be_asked_again_by_a_signal(self):
        self.quitting()
        bar = self.quitting_bar(Snapshot(state=State.READY), keeps_changes=True)
        self.menubar.quit_on_signals()
        signal.raise_signal(signal.SIGTERM)
        bar.quit_if_signalled()
        bar.ask()  # as AppKit then does
        # else the next signal ends the test run
        self.assertNotEqual(signal.getsignal(signal.SIGTERM), signal.SIG_DFL)
        signal.raise_signal(signal.SIGTERM)
        bar.quit_if_signalled()
        bar.ask()
        self.assertEqual(bar.review_window.discard_changes.call_count, 2)
        bar.monitor.stop.assert_not_called()

    def test_quit_waits_for_update_without_asking_to_discard(self):
        app = self.quitting()
        bar = self.quitting_bar(
            Snapshot(state=State.READY, making=1), keeps_changes=True
        )
        bar.review_window.updating = object()
        bar.quit_(None)
        self.assertIn(
            self.menubar.TEXT["quit_force"], self.menubar.tell.call_args.args[0]
        )
        bar.review_window.discard_changes.assert_not_called()
        app.terminate_.assert_not_called()
        bar.monitor.snapshot = Snapshot(state=State.READY)
        bar.refresh_(None)  # The window has not seen the result yet.
        app.terminate_.assert_not_called()
        bar.review_window.updating = None
        bar.review_window.has_changes.return_value = False
        bar.refresh_(None)
        app.terminate_.assert_called_once()

    def test_failed_update_cancels_quit_and_keeps_the_changes(self):
        app = self.quitting()
        bar = self.quitting_bar(
            Snapshot(state=State.READY, making=1), keeps_changes=True
        )
        bar.review_window.updating = object()
        self.assertEqual(bar.ask(), self.menubar.NSTerminateLater)
        bar.review_window.updating = None
        bar.monitor.snapshot = Snapshot(state=State.READY, failure="Update failed")
        bar.refresh_(None)
        app.replyToApplicationShouldTerminate_.assert_called_once_with(False)
        self.assertEqual(bar.quit_state, self.menubar.QuitState.RUNNING)
        bar.monitor.stop.assert_not_called()
        bar.review_window.discard_changes.assert_not_called()

    def test_quitting_waits_for_the_scan_in_progress(self):
        app = self.quitting()
        bar = self.quitting_bar(Snapshot(state=State.SCANNING))
        bar.quit_(None)
        bar.status_line.setTitle_.assert_called_with("Finishing 1 PDF, then quitting…")
        bar.monitor.snapshot = Snapshot(state=State.SCANNING, making=1)
        bar.refresh_(None)
        bar.status_line.setTitle_.assert_called_with("Finishing 2 PDFs, then quitting…")
        app.terminate_.assert_not_called()
        bar.monitor.snapshot = Snapshot(state=State.READY)
        bar.refresh_(None)
        app.terminate_.assert_called_once()
        self.assertEqual(bar.ask(), self.menubar.NSTerminateNow)  # terminate_ asks

    def test_an_idle_quit_from_outside_is_answered_once(self):
        # logout, an Apple event, an update's relaunch, with nothing in
        # progress: the answer is "later", then exactly one reply
        app = self.quitting()
        bar = self.quitting_bar(Snapshot(state=State.READY))
        self.assertEqual(bar.ask(), self.menubar.NSTerminateLater)
        app.terminate_.assert_not_called()
        app.replyToApplicationShouldTerminate_.assert_not_called()
        bar.monitor.stop.assert_called_once()  # the scanner is let go
        bar.refresh_(None)
        bar.refresh_(None)  # a tick before the app ends: nothing more
        app.replyToApplicationShouldTerminate_.assert_called_once_with(True)
        app.terminate_.assert_not_called()

    def test_a_quit_from_outside_waits_for_the_pdfs(self):
        app = self.quitting()
        bar = self.quitting_bar(Snapshot(state=State.READY, making=1))
        self.assertEqual(bar.ask(), self.menubar.NSTerminateLater)
        bar.refresh_(None)
        app.replyToApplicationShouldTerminate_.assert_not_called()
        bar.monitor.snapshot = Snapshot(state=State.READY)
        bar.refresh_(None)
        app.replyToApplicationShouldTerminate_.assert_called_once_with(True)

    def test_a_quit_from_outside_during_the_menus_quit_is_answered(self):
        app = self.quitting()
        bar = self.quitting_bar(Snapshot(state=State.READY, making=1))
        bar.quit_(None)
        self.assertEqual(bar.ask(), self.menubar.NSTerminateLater)
        bar.monitor.snapshot = Snapshot(state=State.READY)
        bar.refresh_(None)
        app.replyToApplicationShouldTerminate_.assert_called_once_with(True)
        app.terminate_.assert_not_called()

    def test_quit_from_the_menu_while_quitting_goes_on_as_it_is(self):
        # asked once whether to drop changes, the scanner let go once
        app = self.quitting()
        bar = self.quitting_bar(Snapshot(state=State.READY, making=1))
        self.assertEqual(bar.ask(), self.menubar.NSTerminateLater)
        bar.quit_(None)
        bar.monitor.stop.assert_called_once()
        bar.review_window.has_changes.assert_called_once()
        bar.monitor.snapshot = Snapshot(state=State.READY)
        bar.refresh_(None)
        app.replyToApplicationShouldTerminate_.assert_called_once_with(True)
        app.terminate_.assert_not_called()

    def test_a_quit_from_outside_can_be_declined_for_changes_under_review(self):
        self.quitting()
        bar = self.quitting_bar(Snapshot(state=State.READY), keeps_changes=True)
        self.assertEqual(bar.ask(), self.menubar.NSTerminateCancel)
        self.assertEqual(bar.quit_state, self.menubar.QuitState.RUNNING)
        bar.monitor.stop.assert_not_called()

    def test_networks_of_one_name_are_told_apart(self):
        from openscansnap import monitor, wifiwindow

        found = [
            monitor.Network("home", "WPA2", "AES", 0),
            monitor.Network("home", "OPEN", "NONE", 0),
            monitor.Network("office", "WPA2", "AES", 0),
        ]
        self.assertEqual(
            [wifiwindow.title(network, found) for network in found],
            ["home (WPA2, AES)", "home (no password)", "office"],
        )

    def test_the_icon_shimmers_while_scanning_and_making_pdfs(self):
        working = self.menubar.working
        self.assertTrue(working(Snapshot(state=State.SCANNING)))
        self.assertTrue(working(Snapshot(state=State.PAPER, making=1)))
        self.assertFalse(working(Snapshot(state=State.PAPER)))

    def test_scanning_needs_paper(self):
        self.assertTrue(self.menubar.can_scan(Snapshot(state=State.PAPER)))
        for state in set(State) - {State.PAPER}:
            self.assertFalse(self.menubar.can_scan(Snapshot(state=state)))

    def test_icon_shows_how_the_scanner_is_connected_or_an_alert(self):
        Icon, Mark = self.menubar.Icon, self.menubar.Mark
        shown = [Icon(True, Mark.WIFI), Icon(True, Mark.USB), Icon(False, None)]
        shown += [Icon(True, Mark.ALERT), Icon(False, Mark.ALERT)]
        icons = {icon: self.menubar.status_icon(icon) for icon in shown}
        for icon in icons.values():
            self.assertTrue(icon.isTemplate())  # follows the light or dark menu bar
            self.assertGreater(icon.size().height, 0)
        described = {i: str(icons[i].accessibilityDescription()) for i in shown}
        self.assertIn("on Wi-Fi", described[Icon(True, Mark.WIFI)])
        self.assertIn("on USB", described[Icon(True, Mark.USB)])
        self.assertIn("attention", described[Icon(False, Mark.ALERT)])
        self.assertIn("scanner off", described[Icon(False, None)])
        # the letter stays put whichever mark is beside it
        self.assertEqual(len({icons[i].size().width for i in shown}), 1)

    def test_every_icon_the_scanner_can_call_for_is_made(self):
        made = set(self.menubar.ICONS)  # what MenuBar makes
        for state in State:
            for via in (*Via, None):
                for failure in ("", "Making the PDF failed"):
                    snapshot = Snapshot(state=state, via=via, failure=failure)
                    with self.subTest(snapshot=snapshot):
                        self.assertIn(self.menubar.icon_of(snapshot), made)

    def test_the_icon_follows_the_scanner(self):
        Icon, Mark = self.menubar.Icon, self.menubar.Mark
        icon_of = self.menubar.icon_of
        shown = {s: icon_of(Snapshot(state=s, via=Via.USB)) for s in State}
        self.assertEqual(
            {s for s, icon in shown.items() if icon == Icon(True, Mark.USB)},
            {State.READY, State.PAPER, State.SCANNING},
        )
        # an error the user must act on: an exclamation mark, not the cable,
        # and the letter dimmed: the scanner cannot be used
        self.assertEqual(
            {s for s, icon in shown.items() if icon == Icon(False, Mark.ALERT)},
            {
                State.NOT_SET_UP,
                State.NOT_CONFIRMED,
                State.BAD_CONFIGURATION,
                State.UNUSABLE,
                State.BUSY,
                State.REFUSED,
            },
        )
        self.assertEqual(shown[State.OFFLINE], Icon(False, None))  # off: no error
        failed = "Making the PDF failed"  # until the next scan
        self.assertEqual(
            icon_of(Snapshot(state=State.PAPER, via=Via.WIFI, failure=failed)),
            Icon(True, Mark.ALERT),
        )
        self.assertEqual(
            icon_of(Snapshot(state=State.OFFLINE, via=Via.WIFI, failure=failed)),
            Icon(False, Mark.ALERT),  # off as well: dimmed
        )

    def test_nothing_is_drawn_up_to_the_edges(self):
        # ink in the outermost pixels means the drawing was cut off there
        from AppKit import (
            NSBitmapImageRep,
            NSCalibratedRGBColorSpace,
            NSGraphicsContext,
            NSMakeRect,
        )

        scale = 2  # a Retina menu bar
        Icon, Mark = self.menubar.Icon, self.menubar.Mark
        for shown in (Icon(False, None), *(Icon(True, mark) for mark in Mark)):
            icon = self.menubar.status_icon(shown)
            width = round(icon.size().width * scale)
            height = round(icon.size().height * scale)
            rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
                None, width, height, 8, 4, True, False, NSCalibratedRGBColorSpace, 0, 0
            )
            NSGraphicsContext.saveGraphicsState()
            NSGraphicsContext.setCurrentContext_(
                NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
            )
            icon.drawInRect_(NSMakeRect(0, 0, width, height))
            NSGraphicsContext.restoreGraphicsState()
            edges = [(x, 0) for x in range(width)] + [
                (x, height - 1) for x in range(width)
            ]
            edges += [(0, y) for y in range(height)] + [
                (width - 1, y) for y in range(height)
            ]
            with self.subTest(icon=shown):
                self.assertEqual(
                    max(rep.colorAtX_y_(x, y).alphaComponent() for x, y in edges), 0
                )
        self.assertLessEqual(icon.size().height, 18)  # Apple's menu bar limit

    def test_letter_is_drawn_whole(self):
        # the drawn S must be as wide as the font says its outline is; a
        # clipped belly makes it narrower
        import numpy as np
        from AppKit import (
            NSAttributedString,
            NSBitmapImageRep,
            NSCalibratedRGBColorSpace,
            NSColor,
            NSFont,
            NSFontAttributeName,
            NSGraphicsContext,
            NSMakeRect,
            NSMakeSize,
            NSRectFill,
            NSStringDrawingUsesDeviceMetrics,
        )

        menubar = self.menubar
        font = NSFont.fontWithName_size_(menubar.ICON_FONT, menubar.ICON_HEIGHT)
        letter = NSAttributedString.alloc().initWithString_attributes_(
            menubar.ICON_LETTER, {NSFontAttributeName: font}
        )
        outline = letter.boundingRectWithSize_options_context_(
            NSMakeSize(1000, 1000), NSStringDrawingUsesDeviceMetrics, None
        ).size
        scale, margin = 8, 8  # pixels per point; white around the icon
        icon = menubar.status_icon(menubar.Icon(True, menubar.Mark.WIFI))
        width = round(icon.size().width * scale) + 2 * margin
        height = round(icon.size().height * scale) + 2 * margin
        rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
            None, width, height, 8, 4, True, False, NSCalibratedRGBColorSpace, 0, 0
        )
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.setCurrentContext_(
            NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
        )
        NSColor.whiteColor().set()
        NSRectFill(NSMakeRect(0, 0, width, height))
        icon.drawInRect_(
            NSMakeRect(margin, margin, width - 2 * margin, height - 2 * margin)
        )
        NSGraphicsContext.restoreGraphicsState()
        pixels = np.frombuffer(bytes(rep.bitmapData()), dtype=np.uint8)
        ink = pixels.reshape(height, rep.bytesPerRow())[:, : width * 4 : 4] < 128
        rows = np.nonzero(ink.any(axis=1))[0]
        letter_height = rows.max() - rows.min() + 1
        # the S is the first run of inked columns from the left
        columns = ink.any(axis=0)
        start = int(np.argmax(columns))
        end = start + int(np.argmin(columns[start:]))
        expected = letter_height * outline.width / outline.height
        self.assertGreater(end - start, 0.97 * expected)


@unittest.skipUnless(APPKIT, "needs PyObjC (macOS)")
class SettingsMenuTest(Offscreen):
    """The scan settings in the menu: what they show, and what choosing one
    saves."""

    def setUp(self):
        super().setUp()
        from AppKit import NSStatusBar

        from openscansnap import config, menubar

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "config.toml"
        load, save = config.load, config.save
        for name, redirected in (
            ("load", lambda path=self.path: load(path)),
            ("save", lambda name, value, path=self.path: save(name, value, path)),
        ):
            patcher = mock.patch.object(config, name, redirected)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(menubar, "open_at_login", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)
        # never a real review window: tests run no event loop, so it would
        # only spin on the owner's screen
        patcher = mock.patch.object(menubar, "ReviewWindow")
        patcher.start()
        self.addCleanup(patcher.stop)
        from openscansnap import review

        self.watcher = mock.Mock(snapshot=Snapshot())
        self.store = review.Store(Path(tmp.name) / "review")
        self.bar = menubar.MenuBar.alloc().initWithMonitor_settings_store_(
            self.watcher, config.load(), self.store
        )
        self.addCleanup(NSStatusBar.systemStatusBar().removeStatusItem_, self.bar.item)
        self.config = config

    def on(self, item) -> bool:
        from AppKit import NSControlStateValueOn

        return item.state() == NSControlStateValueOn

    def saved(self, stem: str):
        """A new scan kept for review, and its PDF saved."""
        import test_review

        scan = test_review.keep(self.store, self.store.root.parent, stem)
        self.watcher.snapshot = Snapshot(saved=scan.pdf)
        self.bar.refresh_(None)
        return scan

    def test_the_menu_shows_the_scanners_state_before_it_changes(self):
        from openscansnap import menubar

        self.assertEqual(
            str(self.bar.status_line.title()), menubar.describe(Snapshot())[0]
        )

    def test_the_window_gives_a_long_error_whole_in_a_tooltip(self):
        error = "Look in " + "/a/long/folder" * 20
        self.watcher.snapshot = Snapshot(State.READY, failure=error)
        self.bar.refresh_(None)
        self.assertIn(error, self.bar.window_detail.toolTip())
        # the app is mostly in the background, where tooltips are off by default
        self.assertTrue(self.bar.window.allowsToolTipsWhenApplicationIsInactive())

    def test_unchanged_scanner_state_skips_the_menu_update(self):
        with mock.patch.object(self.bar, "status_line") as status:
            self.watcher.snapshot = Snapshot(state=State.READY)
            self.bar.refresh_(None)
            status.setTitle_.assert_called_once()
            status.setTitle_.reset_mock()

            self.watcher.snapshot = Snapshot(state=State.READY)
            self.bar.refresh_(None)
            status.setTitle_.assert_not_called()

    def test_a_new_scan_opens_for_review(self):
        self.assertFalse(self.bar.review_item.isEnabled())  # nothing to review
        with mock.patch.object(self.bar, "open_review") as opened:
            scan = self.saved("scan_1")
        self.assertTrue(self.bar.review_item.isEnabled())
        self.assertEqual(opened.call_args.args[0].name, scan.name)
        with mock.patch.object(self.bar, "open_review") as opened:
            self.watcher.snapshot = Snapshot(saved=scan.pdf, message="Updated")
            self.bar.refresh_(None)
        opened.assert_not_called()

    def test_review_waits_from_a_new_scans_start_until_its_pdf_is_saved(self):
        with mock.patch.object(self.bar, "open_review"):
            first = self.saved("scan_1")
            for snapshot in (
                Snapshot(state=State.SCANNING, saved=first.pdf),
                Snapshot(state=State.READY, making=1, saved=first.pdf),
            ):
                with self.subTest(snapshot=snapshot):
                    self.watcher.snapshot = snapshot
                    self.bar.refresh_(None)
                    self.assertFalse(self.bar.review_item.isEnabled())
            self.saved("scan_2")
        self.assertTrue(self.bar.review_item.isEnabled())

    def test_a_scan_that_makes_no_pdf_leaves_the_last_one_to_review(self):
        with mock.patch.object(self.bar, "open_review"):
            first = self.saved("scan_1")
        self.watcher.snapshot = Snapshot(state=State.SCANNING, saved=first.pdf)
        self.bar.refresh_(None)
        self.watcher.snapshot = Snapshot(state=State.READY, saved=first.pdf)
        self.bar.refresh_(None)  # the scan failed before any PDF
        self.assertTrue(self.bar.review_item.isEnabled())

    def test_a_pdf_not_kept_leaves_nothing_to_review(self):
        self.saved("scan_1")
        with mock.patch.object(self.bar, "open_review") as opened:
            self.watcher.snapshot = Snapshot(saved=Path("/tmp/not-kept.pdf"))
            self.bar.refresh_(None)  # its keeping failed: the older scan stays out
        opened.assert_not_called()
        self.assertFalse(self.bar.review_item.isEnabled())

    def test_no_review_after_scans_when_switched_off(self):
        self.config.save("window.review_after_scan", False)
        self.bar.settings = self.config.load()
        with mock.patch.object(self.bar, "open_review") as opened:
            self.saved("scan_1")
        opened.assert_not_called()
        self.assertTrue(self.bar.review_item.isEnabled())  # still from the menu

    def test_changes_under_review_are_not_replaced_by_a_new_scan(self):
        self.bar.review_window = mock.Mock(has_changes=mock.Mock(return_value=True))
        with mock.patch.object(self.bar, "open_review") as opened:
            self.saved("scan_1")
        opened.assert_not_called()

    def test_a_scan_uses_the_settings_file_and_is_kept_for_review(self):
        from openscansnap import menubar

        target = sane.Target("fujitsu:usb", sane.Model(None))
        for debug, raw, stopped in (
            (False, None, None),
            (False, None, OSError("jam")),
            (True, self.config.RAW_DIR, None),
        ):
            self.path.write_text(
                f'version = 3\nout_dir = "/scans"\ndebug = {str(debug).lower()}\n'
                '[scan]\nmode = "photo"\n'
            )
            with (
                self.subTest(debug=debug),
                mock.patch.object(menubar.job, "scan", autospec=True) as scan,
                mock.patch.object(menubar.job, "finish", autospec=True) as finish,
            ):
                scan.return_value.stopped = stopped
                scanned = menubar.scan_with_settings(target, self.store)
                self.assertEqual(
                    scanned.feeder_empty, scan.return_value.stopped is None
                )
                options, *rest = scan.call_args.args
                self.assertEqual((options.mode, rest), (ScanMode.PHOTO, [target, raw]))
                self.path.write_text("version = 3\n")  # changed after the scan
                scanned.make_pdf(print)
                finish.assert_called_once_with(
                    scan.return_value, Path("/scans"), options, print, self.store.keep
                )

    def test_the_menu_says_what_to_do_about_a_problem(self):
        for snapshot, told in (
            (Snapshot(State.REFUSED), "Scanner password"),
            (Snapshot(State.OFFLINE), "paper chute"),
            (Snapshot(State.NOT_CONFIRMED, message="Found X"), "Find scanner"),
            (Snapshot(State.READY, failure="Paper jam"), "Paper jam"),
        ):
            with (
                self.subTest(snapshot=snapshot),
                mock.patch.object(self.bar, "show_window"),
            ):
                self.watcher.snapshot = snapshot
                self.bar.refresh_(None)
                self.assertFalse(self.bar.detail_line.isHidden())
                shown = str(self.bar.detail_line.attributedTitle().string())
                self.assertIn(told, shown.replace("\n", " "))
        self.watcher.snapshot = Snapshot(State.READY, message="Saved scan.pdf")
        self.bar.refresh_(None)
        self.assertTrue(self.bar.detail_line.isHidden())

    def found(self, *hosts):
        from openscansnap import discovery

        return tuple(
            discovery.Found(host, "iX500", "aa:aa:aa:aa:aa:aa", None, "X")
            for host in hosts
        )

    def idle(self, mode=None):
        """Let the run loop do what waits for the app to be idle."""
        from Foundation import NSDate, NSDefaultRunLoopMode, NSRunLoop

        end = NSDate.dateWithTimeIntervalSinceNow_(0.1)
        while end.timeIntervalSinceNow() > 0:  # each run ends at the first event
            NSRunLoop.currentRunLoop().runMode_beforeDate_(
                mode or NSDefaultRunLoopMode, end
            )

    def finds(self, *hosts):
        """The monitor finds scanners that do not name this Mac."""
        self.watcher.snapshot = Snapshot(State.NOT_CONFIRMED, found=self.found(*hosts))
        self.bar.refresh_(None)

    def test_the_app_asks_once_about_the_scanners_found(self):
        from AppKit import NSEventTrackingRunLoopMode

        from openscansnap import menubar

        with mock.patch.object(menubar, "ask", return_value=False) as asked:
            self.finds("10.0.0.2", "10.0.0.3")
            asked.assert_not_called()  # the timer goes on while the app asks
            self.idle(NSEventTrackingRunLoopMode)
            asked.assert_not_called()  # a menu is open
            self.idle()
            asked.assert_called_once()
            self.finds("10.0.0.2")
            self.idle()
        asked.assert_called_once()
        self.assertEqual(asked.call_args.args[2].numberOfItems(), 2)
        self.watcher.reconnect.assert_not_called()  # cancelled

    def test_no_question_about_a_scanner_no_longer_to_choose(self):
        from openscansnap import menubar

        with mock.patch.object(menubar, "ask", return_value=False) as asked:
            self.finds("10.0.0.2")
            self.watcher.snapshot = Snapshot(State.READY, via=Via.USB)
            self.idle()
            asked.assert_not_called()
            self.finds("10.0.0.2")
            self.bar.quit_state = menubar.QuitState.FINISHING
            self.idle()
            asked.assert_not_called()
            self.bar.quit_state = menubar.QuitState.RUNNING
            self.finds("10.0.0.2")
            self.idle()
        asked.assert_called_once()

    def test_the_app_does_not_ask_while_the_user_searches(self):
        from openscansnap import menubar

        with (
            mock.patch.object(self.bar, "search"),
            mock.patch.object(menubar, "alert"),
            mock.patch.object(menubar, "ask", return_value=False) as asked,
        ):
            self.bar.findScanner_(None)
            self.finds("10.0.0.2")
            self.idle()
            asked.assert_not_called()
            self.bar.offer([], "none")  # it was still waking up
            self.bar.refresh_(None)
            self.idle()
            asked.assert_called_once()

    def test_a_search_that_asked_leaves_nothing_to_ask(self):
        from openscansnap import menubar

        with mock.patch.object(menubar, "ask", return_value=False) as asked:
            self.bar.offer(self.found("10.0.0.2", "10.0.0.3"), "")
            self.finds("10.0.0.2")
            self.idle()
        asked.assert_called_once()

    def test_the_question_tells_scanners_apart_by_serial_number(self):
        from openscansnap import discovery, menubar

        found = [
            discovery.Found("10.0.0.2", "iX500", "aa:aa:aa:aa:aa:aa", 1, "A1B2C30001"),
            discovery.Found(
                "10.0.0.3", "iX500", "bb:bb:bb:bb:bb:bb", None, "A1B2C30002"
            ),
        ]
        with (
            mock.patch.object(menubar.scanner, "this_hostid", return_value=1),
            mock.patch.object(menubar, "ask", return_value=False) as asked,
            self.assertNoLogs("openscansnap"),
        ):
            self.bar.choose_scanner(found)
        choices = asked.call_args.args[2]
        first, second = map(str, choices.itemTitles())
        self.assertIn("A1B2C30001", first)
        self.assertIn("set up with this Mac", first)
        self.assertIn("A1B2C30002", second)
        self.assertNotIn("set up with this Mac", second)
        choices.sizeToFit()  # the longest one, in full
        self.assertLessEqual(choices.frame().size.width, menubar.SCANNERS_WIDTH)

    def test_a_link_shows_where_the_label_of_the_selected_scanner_is(self):
        from AppKit import NSAlertFirstButtonReturn

        from openscansnap import discovery, menubar

        found = [
            discovery.Found("10.0.0.2", "iX1600", "aa:aa:aa:aa:aa:aa", None, "X1"),
            discovery.Found("10.0.0.3", "iX500", "bb:bb:bb:bb:bb:bb", None, "X2"),
        ]

        def answer(panel):
            note, choices = panel.accessoryView().subviews()
            choices.selectItemAtIndex_(1)
            told = str(note.string())
            link, (start, length) = (
                note.textStorage().attribute_atIndex_effectiveRange_(
                    "NSLink", told.index("See where"), None
                )
            )
            self.assertEqual(told[start : start + length], menubar.TEXT["find_picture"])
            note.clickedOnLink_atIndex_(link, start)
            return NSAlertFirstButtonReturn + 1

        with (
            mock.patch.object(menubar.activity, "answer", answer),
            mock.patch.object(menubar, "NSApplication"),
            mock.patch.object(menubar, "NSWorkspace") as workspace,
        ):
            self.bar.choose_scanner(found)
        opened = workspace.sharedWorkspace().openURL_.call_args.args[0]
        self.assertTrue(str(opened.absoluteString()).endswith("?model=ix500"))

    def test_the_only_scanner_a_search_finds_is_used_without_a_question(self):
        from openscansnap import menubar

        found = self.found("10.0.0.2")
        with (
            mock.patch.object(menubar, "ask") as asked,
            mock.patch.object(menubar.scanner, "use") as use,
        ):
            self.bar.offer(found, "")
        asked.assert_not_called()
        use.assert_called_once_with(found[0])
        self.watcher.reconnect.assert_called_once()

    def test_no_search_starts_while_the_app_asks(self):
        from openscansnap import menubar

        enabled = []

        def ask(*_args, **_kwargs):
            enabled.append(self.bar.find_item.isEnabled())
            return False

        with mock.patch.object(menubar, "ask", ask):
            self.bar.choose_scanner(self.found("10.0.0.2"))
        self.assertEqual(enabled, [False])
        self.assertTrue(self.bar.find_item.isEnabled())

    def test_return_does_not_choose_a_scanner(self):
        # the question can appear while the user types in another app
        from AppKit import NSAlertFirstButtonReturn, NSTextField

        from openscansnap import menubar

        keys = []

        def answer(panel):
            keys.append([str(each.keyEquivalent()) for each in panel.buttons()])
            return NSAlertFirstButtonReturn + 1

        with (
            mock.patch.object(menubar.activity, "answer", answer),
            mock.patch.object(menubar, "NSApplication"),
        ):
            self.bar.choose_scanner(self.found("10.0.0.2"))
            menubar.ask("Title", "Body", NSTextField.alloc().init(), "Save")
        self.assertNotIn("\r", keys[0])
        self.assertEqual(keys[1][0], "\r")

    def test_the_scanner_the_user_picks_is_used(self):
        from openscansnap import menubar

        found = self.found("10.0.0.2", "10.0.0.3")

        def pick_second(_title, _body, choices, _action, **_):
            self.assertEqual(choices.numberOfItems(), 2)
            choices.selectItemAtIndex_(1)
            return True

        with (
            mock.patch.object(menubar.scanner, "this_hostid", return_value=1),
            mock.patch.object(menubar.scanner, "use") as use,
        ):
            with mock.patch.object(menubar, "ask", return_value=False):
                self.bar.offer(found, "")
            use.assert_not_called()
            self.watcher.reconnect.assert_not_called()
            with mock.patch.object(menubar, "ask", side_effect=pick_second):
                self.bar.offer(found, "")
        use.assert_called_once_with(found[1])
        self.watcher.reconnect.assert_called_once()

    def test_find_scanner_is_in_the_menu_but_for_a_scanner_on_usb(self):
        from AppKit import NSApplication

        from openscansnap import menubar

        for capable, via, hidden in (
            (True, None, False),
            (True, Via.WIFI, False),
            (True, Via.USB, True),
            (False, None, True),
        ):
            with (
                self.subTest(capable=capable, via=via),
                mock.patch.object(menubar.sane, "WIFI_CAPABLE", capable),
            ):
                self.bar.seen = None
                self.watcher.snapshot = Snapshot(State.READY, via=via)
                self.bar.refresh_(None)
                self.assertEqual(self.bar.find_item.isHidden(), hidden)
        item = self.bar.find_item
        searched = threading.Event()
        with mock.patch.object(self.bar, "search", searched.set):
            NSApplication.sharedApplication().sendAction_to_from_(
                item.action(), item.target(), item
            )
            self.assertTrue(searched.wait(5))
        self.assertFalse(item.isEnabled())  # until the search ends

    def test_a_scanner_that_cannot_be_saved_is_told(self):
        from openscansnap import menubar

        found = self.found("10.0.0.2")
        with (
            mock.patch.object(menubar.scanner, "this_hostid", return_value=1),
            mock.patch.object(
                menubar.scanner, "use", side_effect=sane.ScanError("read-only")
            ),
            mock.patch.object(menubar, "ask", return_value=True),
            mock.patch.object(menubar, "alert") as alert,
        ):
            self.bar.offer(found, "")
        self.assertIn("read-only", alert.call_args.args)
        self.watcher.reconnect.assert_not_called()

    def test_macos_tells_the_app_that_its_menu_opens(self):
        menu = self.bar.item.menu()
        self.path.write_text('version = 3\n[scan]\nmode = "photo"\n')
        menu.delegate().menuNeedsUpdate_(menu)
        self.assertTrue(self.on(self.bar.modes[ScanMode.PHOTO]))

    def test_a_search_that_finds_nothing_says_so(self):
        from openscansnap import menubar

        with (
            mock.patch.object(menubar, "alert") as alert,
            mock.patch.object(menubar.scanner, "search", side_effect=OSError("no net")),
            mock.patch.object(
                menubar.AppHelper, "callAfter", side_effect=lambda f, *args: f(*args)
            ),
            self.assertLogs("openscansnap.menubar", "ERROR"),
        ):
            self.bar.search()
        self.assertIn("no net", alert.call_args.args[1])
        self.assertTrue(self.bar.find_item.isEnabled())

    def test_opening_the_menu_shows_settings_changed_by_hand(self):
        self.path.write_text('version = 3\n[scan]\nmode = "photo"\n')
        self.bar.menuNeedsUpdate_(None)
        self.assertTrue(self.on(self.bar.modes[ScanMode.PHOTO]))
        self.path.write_text("not toml")
        with self.assertLogs("openscansnap.menubar", "WARNING"):
            self.bar.menuNeedsUpdate_(None)
        self.assertTrue(self.on(self.bar.modes[ScanMode.PHOTO]))

    def test_a_scan_is_forgotten_soon_after_its_pdf_is_deleted(self):
        from openscansnap import menubar

        with mock.patch.object(self.bar, "open_review"):
            scan = self.saved("scan_1")
        scan.pdf.unlink()
        with (
            mock.patch.object(menubar, "PRUNE_SECONDS", 0),
            mock.patch.object(menubar.threading, "Thread") as thread,
            mock.patch.object(
                menubar.AppHelper, "callAfter", side_effect=lambda f, *args: f(*args)
            ),
        ):
            self.watcher.snapshot = Snapshot(State.SCANNING, saved=scan.pdf)
            self.bar.refresh_(None)
            thread.assert_not_called()  # the next scan prunes
            self.watcher.snapshot = Snapshot(State.READY, saved=scan.pdf)
            self.bar.refresh_(None)
            thread.call_args.kwargs["target"]()
        self.assertFalse(scan.folder.exists())
        self.assertFalse(self.bar.review_item.isEnabled())

    def test_startup_waits_for_recovery_before_offering_an_older_scan(self):
        from openscansnap import menubar, review

        first = self.saved("scan_1")
        self.store.hold(first)
        second = self.saved("scan_2")
        review.write(second, staged_pdf=second.pdf)
        self.store.release(first)
        self.watcher.snapshot = Snapshot()  # No scan yet in this session.
        self.assertIsNone(self.bar.show_reviewable())
        self.assertFalse(self.bar.review_item.isEnabled())
        with mock.patch.object(
            menubar.AppHelper, "callAfter", side_effect=lambda f, *args: f(*args)
        ):
            self.bar.prune()
        self.assertEqual(self.bar.show_reviewable(), second)
        self.assertTrue(self.bar.review_item.isEnabled())

    def test_recovery_enables_review_only_for_the_last_saved_pdf(self):
        from openscansnap import menubar, review

        scan = self.saved("scan_1")
        review.write(scan, staged_pdf=scan.pdf)
        with mock.patch.object(menubar, "alert"):
            self.bar.reviewLastScan_(None)
        self.assertFalse(self.bar.review_item.isEnabled())
        with mock.patch.object(
            menubar.AppHelper, "callAfter", side_effect=lambda f, *args: f(*args)
        ):
            self.bar.prune()
            self.assertTrue(self.bar.review_item.isEnabled())
            self.watcher.snapshot = Snapshot(saved=Path("/tmp/not-kept.pdf"))
            self.bar.refresh_(None)
            self.bar.prune()
            self.assertFalse(self.bar.review_item.isEnabled())

    def test_a_drive_that_does_not_answer_is_asked_once(self):
        from openscansnap import menubar

        with (
            mock.patch.object(menubar, "PRUNE_SECONDS", 0),
            mock.patch.object(menubar.threading, "Thread") as thread,
        ):
            thread.return_value.is_alive.return_value = True
            for _ in range(3):
                self.bar.prune_when_due(Snapshot(State.READY))
        thread.return_value.start.assert_called_once()

    def test_a_scans_folder_that_cannot_be_made_is_told(self):
        from openscansnap import menubar

        blocked = self.path.with_name("file")
        blocked.write_text("")
        self.config.save("out_dir", str(blocked / "scans"))
        self.bar.settings = self.config.load()
        with mock.patch.object(menubar, "alert") as alert:
            self.bar.openFolder_(None)
        alert.assert_called_once()

    def test_the_app_starts_though_the_review_store_cannot_be_cleared(self):
        from openscansnap import menubar

        store = mock.Mock()
        store.prune.side_effect = PermissionError(1, "Operation not permitted")
        with self.assertLogs("openscansnap.menubar", "ERROR"):
            menubar.clear_review(store)

    def test_review_last_scan_opens_the_latest_showing_the_setting(self):
        from openscansnap import menubar

        self.config.save("window.review_after_scan", False)
        self.bar.settings = self.config.load()
        scan = self.saved("scan_1")
        with mock.patch.object(menubar, "ReviewWindow") as kind:
            self.bar.reviewLastScan_(None)
        made = kind.alloc.return_value.initWithStore_monitor_setAfterScan_
        shown = made.return_value.show
        self.assertEqual(shown.call_args.args[0].name, scan.name)
        self.assertIs(shown.call_args.args[1], False)
        made.call_args.args[2](True)  # the window's checkbox
        self.assertTrue(self.config.load().review_after_scan)

    def test_the_menus_review_checkbox_and_the_windows_set_one_setting(self):
        self.assertTrue(self.on(self.bar.after_scan))  # on by default
        self.bar.review_window = mock.Mock()
        self.bar.toggleReviewAfterScan_(None)
        self.assertFalse(self.config.load().review_after_scan)
        self.assertFalse(self.on(self.bar.after_scan))
        self.bar.review_window.show_after_scan.assert_called_with(False)

    def test_updating_a_pdf_does_not_offer_a_scan_that_was_not_kept(self):
        self.saved("scan_1")
        missing = Path("/tmp/not-kept.pdf")
        self.watcher.snapshot = Snapshot(saved=missing)
        self.bar.refresh_(None)
        self.watcher.snapshot = Snapshot(saved=missing, message="Updated")
        self.bar.refresh_(None)
        self.assertFalse(self.bar.review_item.isEnabled())

    def test_the_windows_checkbox_sets_the_menus_too(self):
        from openscansnap import menubar

        self.saved("scan_1")  # opened for review
        made = (
            menubar.ReviewWindow.alloc.return_value.initWithStore_monitor_setAfterScan_
        )
        made.call_args.args[2](False)  # the window's checkbox, unticked
        self.assertFalse(self.on(self.bar.after_scan))
        with mock.patch.object(self.bar, "open_review") as opened:
            self.saved("scan_2")
        opened.assert_not_called()

    def test_about_reopens_the_same_panel(self):
        from openscansnap import menubar

        with mock.patch.object(menubar, "AboutPanel") as panel:
            self.bar.about_(None)
            self.bar.about_(None)

        panel.alloc.assert_called_once_with()
        panel.alloc.return_value.init.assert_called_once_with()
        self.assertEqual(panel.alloc.return_value.init.return_value.open.call_count, 2)

    def test_defaults_are_shown(self):
        self.assertEqual(
            [mode for mode, item in self.bar.modes.items() if self.on(item)],
            [ScanMode.AUTO],
        )
        self.assertEqual(
            [quality for quality, item in self.bar.qualities.items() if self.on(item)],
            [Quality.HIGH],
        )
        for step in self.steps():
            with self.subTest(step=step):
                self.assertTrue(
                    self.on(self.step(step)) and self.step(step).isEnabled()
                )

    def test_choosing_a_mode_saves_it_and_moves_the_mark(self):
        self.bar.chooseMode_(self.bar.modes[ScanMode.GRAY])
        self.assertEqual(self.config.load().options.mode, ScanMode.GRAY)
        self.assertEqual(
            [mode for mode, item in self.bar.modes.items() if self.on(item)],
            [ScanMode.GRAY],
        )

    def test_steps_a_mode_rules_out_show_off_and_cannot_change(self):
        self.bar.chooseMode_(self.bar.modes[ScanMode.PHOTO])
        for step in ("remove_blank", "clean_up"):
            item = self.step(step)
            self.assertFalse(self.on(item) or item.isEnabled(), step)
        for step in ("straighten", "upright", "searchable"):
            item = self.step(step)
            self.assertTrue(self.on(item) and item.isEnabled(), step)
        # show-through: Keep, and no other choice
        self.assertEqual(self.shown_show_through(), ShowThrough.KEEP)
        self.assertFalse(
            any(i.isEnabled() for i in self.bar.processing["show_through"].values())
        )
        # back to automatic: the steps are as they were
        self.bar.chooseMode_(self.bar.modes[ScanMode.AUTO])
        self.assertTrue(all(self.on(self.step(step)) for step in self.steps()))
        self.assertEqual(self.shown_show_through(), ShowThrough.GRAY_AND_COLOR)

    def test_the_menu_shows_what_each_mode_sets(self):
        for mode in ScanMode:
            self.bar.chooseMode_(self.bar.modes[mode])
            fixed = options.MODE_FIXES.get(mode, {})
            for name, items in self.bar.processing.items():
                for value, item in items.items():
                    with self.subTest(mode=mode, name=name, value=value):
                        self.assertEqual(item.isEnabled(), name not in fixed)
                        if name in fixed:
                            self.assertEqual(self.on(item), fixed[name] == value)

    def test_a_choice_the_mode_sets_cannot_change_even_when_it_agrees(self):
        # Keep chosen, then Photo: Photo keeps too, and the menu still must
        # not offer the choices Photo ignores
        self.bar.chooseProcessing_(
            self.bar.processing["show_through"][ShowThrough.KEEP]
        )
        self.bar.toggleStep_(self.step("clean_up"))  # off, as Photo sets it
        self.bar.chooseMode_(self.bar.modes[ScanMode.PHOTO])
        self.assertFalse(
            any(i.isEnabled() for i in self.bar.processing["show_through"].values())
        )
        self.assertFalse(self.step("clean_up").isEnabled())

    def steps(self) -> list[str]:
        """The Processing options that are switches."""
        return [n for n, items in self.bar.processing.items() if list(items) == [True]]

    def step(self, name: str):
        """The menu item of the Processing switch name."""
        return self.bar.processing[name][True]

    def shown_show_through(self) -> str:
        (shown,) = [
            v
            for v, item in self.bar.processing["show_through"].items()
            if self.on(item)
        ]
        return shown

    def test_show_through_is_one_of_three_choices(self):
        self.assertEqual(
            [
                str(item.title())
                for item in self.bar.processing["show_through"].values()
            ],
            ["Remove on gray and color pages", "Remove on every page", "Keep"],
        )
        processing = [
            str(item.title()) for item in self.step("straighten").menu().itemArray()
        ]
        self.assertEqual(processing.index("Show-through"), 3)  # after blank pages
        self.bar.chooseProcessing_(
            self.bar.processing["show_through"][ShowThrough.KEEP]
        )
        self.assertEqual(self.config.load().options.show_through, ShowThrough.KEEP)
        self.assertEqual(self.shown_show_through(), ShowThrough.KEEP)

    def test_switching_a_step_off_and_on(self):
        item = self.step("searchable")
        self.bar.toggleStep_(item)
        self.assertFalse(self.config.load().options.searchable)
        self.assertFalse(self.on(item))
        self.bar.toggleStep_(item)
        self.assertTrue(self.config.load().options.searchable)

    def test_choosing_a_quality(self):
        self.bar.chooseQuality_(self.bar.qualities[Quality.DRAFT])
        self.assertEqual(self.config.load().options.quality, Quality.DRAFT)

    def test_the_last_language_stays(self):
        self.bar.toggleLanguage_(self.bar.languages["eng"])  # leaves Automatic
        self.assertEqual(self.config.load().options.languages, ["eng"])
        self.bar.toggleLanguage_(self.bar.languages["eng"])
        self.assertEqual(self.config.load().options.languages, ["eng"])
        self.assertTrue(self.on(self.bar.languages["eng"]))

    def test_automatic_language_is_the_default_and_can_be_chosen_again(self):
        automatic = self.bar.languages[options.AUTOMATIC_LANGUAGE]
        self.assertTrue(self.on(automatic))
        self.bar.toggleLanguage_(self.bar.languages["eng"])
        self.assertFalse(self.on(automatic))
        self.bar.toggleLanguage_(automatic)
        self.assertEqual(
            self.config.load().options.language, options.AUTOMATIC_LANGUAGE
        )
        self.assertTrue(self.on(automatic))
        self.assertFalse(self.on(self.bar.languages["eng"]))


@unittest.skipUnless(APPKIT, "needs PyObjC (macOS)")
class AppIconTest(Offscreen):
    def test_icon_is_drawn_at_full_size(self):
        from openscansnap import appicon

        rep = appicon.bitmap()
        self.assertEqual((rep.pixelsWide(), rep.pixelsHigh()), (appicon.CANVAS,) * 2)
        corner = rep.colorAtX_y_(0, 0)  # outside the rounded square
        self.assertEqual(corner.alphaComponent(), 0)
        middle = rep.colorAtX_y_(appicon.CANVAS // 2, appicon.CANVAS // 2)
        self.assertEqual(middle.alphaComponent(), 1)


if __name__ == "__main__":
    unittest.main()
