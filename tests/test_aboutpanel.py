"""Tests of the native About window and its buttons."""

import importlib.util
import unittest
from unittest import mock

from offscreen import Offscreen

from openscansnap import APP_NAME, HOMEPAGE, __version__

APPKIT = importlib.util.find_spec("AppKit") is not None


@unittest.skipUnless(APPKIT, "needs PyObjC (macOS)")
class AboutPanelTest(Offscreen):
    def test_app_identity_and_both_buttons(self):
        from AppKit import NSApplication, NSApplicationActivationPolicyProhibited

        from openscansnap import aboutpanel

        app = NSApplication.sharedApplication()
        app.setActivationPolicy_(NSApplicationActivationPolicyProhibited)
        panel = aboutpanel.AboutPanel.alloc().init()
        window = panel.window
        window.setAlphaValue_(0)
        self.addCleanup(window.close)
        self.assertEqual(window.title(), f"About {APP_NAME}")
        self.assertFalse(window.isReleasedWhenClosed())

        icon, name, version, project, coffee = window.contentView().arrangedSubviews()
        self.assertIsNotNone(icon.image())
        self.assertEqual(name.stringValue(), APP_NAME)
        self.assertEqual(version.stringValue(), f"Version {__version__}")
        self.assertEqual(project.title(), "Project on GitHub")
        self.assertEqual(coffee.accessibilityLabel(), "Buy me a coffee")
        self.assertIsNotNone(coffee.image())
        self.assertFalse(coffee.isBordered())

        with mock.patch.object(aboutpanel, "NSWorkspace") as workspace:
            for button in (project, coffee):
                self.assertTrue(
                    app.sendAction_to_from_(button.action(), button.target(), button)
                )
        calls = workspace.sharedWorkspace.return_value.openURL_.call_args_list
        self.assertEqual(
            [call.args[0].absoluteString() for call in calls],
            [HOMEPAGE, "https://www.buymeacoffee.com/thomer"],
        )
