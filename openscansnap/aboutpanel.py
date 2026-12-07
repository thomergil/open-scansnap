"""The app's About window, with its version and project and support links."""

from pathlib import Path

import objc
from AppKit import (
    NSApplication,
    NSBackingStoreBuffered,
    NSButton,
    NSFont,
    NSFontWeightSemibold,
    NSImage,
    NSImageOnly,
    NSImageView,
    NSLayoutAttributeCenterX,
    NSStackView,
    NSTextField,
    NSUserInterfaceLayoutOrientationVertical,
    NSWindow,
    NSWindowStyleMaskClosable,
    NSWindowStyleMaskTitled,
    NSWorkspace,
)
from Foundation import NSURL, NSEdgeInsetsMake, NSMakeRect, NSMakeSize, NSObject

from . import APP_NAME, HOMEPAGE, __version__, appicon

COFFEE_URL = "https://www.buymeacoffee.com/thomer"
COFFEE_LABEL = "Buy me a coffee"
COFFEE_IMAGE = Path(__file__).with_name("buy-me-a-coffee.png")
COFFEE_WIDTH = 174.0


class AboutPanel(NSObject):
    def init(self):
        self = objc.super(AboutPanel, self).init()  # noqa: PLW0642 - PyObjC's init pattern

        icon = appicon.image()
        icon.setSize_(NSMakeSize(64, 64))
        image_view = NSImageView.imageViewWithImage_(icon)
        image_view.setAccessibilityElement_(False)

        name = NSTextField.labelWithString_(APP_NAME)
        name.setFont_(NSFont.systemFontOfSize_weight_(19, NSFontWeightSemibold))
        version = NSTextField.labelWithString_(f"Version {__version__}")
        project = NSButton.buttonWithTitle_target_action_(
            "Project on GitHub", self, "openProject:"
        )
        coffee = NSButton.buttonWithTitle_target_action_(
            COFFEE_LABEL, self, "openCoffee:"
        )
        image = NSImage.alloc().initWithContentsOfFile_(str(COFFEE_IMAGE))
        if image is not None:
            natural_size = image.size()
            image.setSize_(
                NSMakeSize(
                    COFFEE_WIDTH,
                    COFFEE_WIDTH * natural_size.height / natural_size.width,
                )
            )
            coffee.setImage_(image)
            coffee.setImagePosition_(NSImageOnly)
            coffee.setBordered_(False)
        coffee.setAccessibilityLabel_(COFFEE_LABEL)

        stack = NSStackView.stackViewWithViews_(
            [image_view, name, version, project, coffee]
        )
        stack.setOrientation_(NSUserInterfaceLayoutOrientationVertical)
        stack.setAlignment_(NSLayoutAttributeCenterX)
        stack.setEdgeInsets_(NSEdgeInsetsMake(22, 28, 22, 28))
        stack.setSpacing_(10)
        size = stack.fittingSize()
        self.window = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, max(304, size.width), size.height),
            NSWindowStyleMaskTitled | NSWindowStyleMaskClosable,
            NSBackingStoreBuffered,
            False,
        )
        self.window.setTitle_(f"About {APP_NAME}")
        self.window.setContentView_(stack)
        self.window.setReleasedWhenClosed_(False)
        self.window.setAutorecalculatesKeyViewLoop_(True)
        self.window.center()
        return self

    @objc.python_method
    def open(self) -> None:
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        self.window.makeKeyAndOrderFront_(None)

    def openProject_(self, _sender) -> None:
        NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(HOMEPAGE))

    def openCoffee_(self, _sender) -> None:
        NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(COFFEE_URL))
