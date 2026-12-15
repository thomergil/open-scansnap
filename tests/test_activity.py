"""User actions are logged without the text or values the user entered."""

import unittest

from AppKit import (
    NSBackingStoreBuffered,
    NSClickGestureRecognizer,
    NSMakeRect,
    NSPopUpButton,
    NSSecureTextField,
    NSWindow,
    NSWindowCloseButton,
    NSWindowStyleMaskClosable,
    NSWindowStyleMaskTitled,
)

from openscansnap import activity


class DescribedTest(unittest.TestCase):
    def test_a_password_or_network_name_never_reaches_the_log(self):
        field = NSSecureTextField.alloc().initWithFrame_(NSMakeRect(0, 0, 100, 20))
        field.setStringValue_("hunter2")
        networks = NSPopUpButton.alloc().initWithFrame_pullsDown_(
            NSMakeRect(0, 0, 100, 20), False
        )
        networks.addItemWithTitle_("Home Wi-Fi")
        for sender in (field, networks):
            with self.subTest(sender=type(sender).__name__):
                told = activity.described(sender)
                self.assertNotIn("hunter2", told)
                self.assertNotIn("Home Wi-Fi", told)


class LoggedTest(unittest.TestCase):
    def test_a_popups_own_menu_item_is_not_logged(self):
        networks = NSPopUpButton.alloc().initWithFrame_pullsDown_(
            NSMakeRect(0, 0, 100, 20), False
        )
        networks.addItemWithTitle_("Home Wi-Fi")
        item = networks.itemAtIndex_(0)
        self.assertIsNone(activity.logged(item.action(), item))

    def test_a_gesture_recognizer_is_not_logged(self):
        recognizer = NSClickGestureRecognizer.alloc().init()
        action = "_gestureRecognizerTrackingAction:"
        self.assertIsNone(activity.logged(action, recognizer))

    def test_a_windows_close_button_is_logged_as_such(self):
        window = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, 100, 100),
            NSWindowStyleMaskTitled | NSWindowStyleMaskClosable,
            NSBackingStoreBuffered,
            True,
        )
        close = window.standardWindowButton_(NSWindowCloseButton)
        self.assertEqual(
            activity.logged("_close:", close), "window close button (_close:)"
        )


if __name__ == "__main__":
    unittest.main()
