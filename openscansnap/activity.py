"""Log user actions to logs.USER.

Every action sent through App.sendAction_to_from_ (menu items, buttons,
popups, window close buttons) is logged, as is every alert answer (see
answer()).

Actions from senders that are neither menu items nor controls, such as
gesture recognizers, are not logged. A popup button's own menu item is not
logged either, because the popup sends its own action right after it.

Controls are identified only by text the app set, never by their contents.
A text field may hold a password and popup titles may be user data such as
a Wi-Fi network name, so popups are logged by the selected item's
representedObject.
"""

import objc
from AppKit import (
    NSAlertFirstButtonReturn,
    NSApplication,
    NSButton,
    NSControl,
    NSMenuItem,
    NSPopUpButton,
    NSPopUpButtonCell,
    NSWindowCloseButton,
)

from .logs import USER

PATH_SEPARATOR = " ▸ "


class App(NSApplication):
    """NSApplication subclass that logs user actions.

    App.sharedApplication() must be called before any other code requests
    the shared application.
    """

    def sendAction_to_from_(self, action, target, sender) -> bool:
        if (line := logged(action, sender)) is not None:
            USER.info("%s", line)
        return objc.super(App, self).sendAction_to_from_(action, target, sender)


def logged(action, sender) -> str | None:
    """Return the log line for an action, or None if no user chose it."""
    if action is None or not isinstance(sender, (NSMenuItem, NSControl)):
        return None
    # A popup button's items target its cell, which is set when the item is
    # added. The popup then sends its own action, which is logged instead.
    in_popup = isinstance(sender, NSMenuItem) and isinstance(
        sender.target(), NSPopUpButtonCell
    )
    if in_popup:
        return None
    return f"{described(sender)} ({action})"


def described(sender) -> str:
    """Describe sender the way the user sees it, without its contents."""
    if isinstance(sender, NSMenuItem):
        return "menu " + menu_path(sender)
    if isinstance(sender, NSPopUpButton):  # Subclass of NSButton; check first.
        item = sender.selectedItem()
        value = item.representedObject() if item is not None else None
        return "popup" if value is None else f"popup: {value}"
    if isinstance(sender, NSButton):
        window = sender.window()
        closes = window is not None and (
            window.standardWindowButton_(NSWindowCloseButton) == sender
        )
        if closes:
            return "window close button"
        return f"button {sender.title() or sender.toolTip() or ''}".rstrip()
    return type(sender).__name__


def menu_path(item: NSMenuItem) -> str:
    """Return the item's title prefixed by the titles of its parent menus."""
    titles = [item.title()]
    menu = item.menu()
    while menu is not None and (parent := menu.supermenu()) is not None:
        titles.append(parent.itemAtIndex_(parent.indexOfItemWithSubmenu_(menu)).title())
        menu = parent
    return PATH_SEPARATOR.join(reversed(titles))


def answer(alert) -> int:
    """Run the alert modally and log its message and the chosen button. The app
    can quit meanwhile: by default an open alert refuses to when the user logs out."""
    alert.window().setPreventsApplicationTerminationWhenModal_(False)
    response = alert.runModal()
    buttons = alert.buttons()
    index = response - NSAlertFirstButtonReturn
    chosen = buttons[index].title() if 0 <= index < len(buttons) else response
    USER.info("answered %r: %s", alert.messageText(), chosen)
    return response
