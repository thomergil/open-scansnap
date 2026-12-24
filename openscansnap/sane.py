"""SANE configuration and scanning through the patched fujitsu backend.

The backend in sane-backends/ (branch vens) is built into sane-prefix/; see
docs/DEVELOPMENT.md. Its configuration lives in CONFIG_DIR, not in the build tree.
"""

import contextlib
import functools
import ipaddress
import logging
import os
import plistlib
import re
import signal
import subprocess
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from xml.parsers.expat import ExpatError

from . import bundle, discovery, files

log = logging.getLogger(__name__)

SCANIMAGE = bundle.SCANIMAGE
CONFIG_DIR = Path.home() / ".config" / "open-scansnap" / "sane.d"
SCANSNAP_HOME_SETTINGS = (
    Path.home()
    / "Library"
    / "Preferences"
    / "com.fujitsu.pfu.ScanSnapHomeSetting.plist"
)
BACKEND = "fujitsu"
DEVICE_PREFIX = "fujitsu:wifi:"
# Device name for the first scanner on USB. The patched backend uses
# "fujitsu:usb" so it does not probe Wi-Fi scanners; stock SANE has no Wi-Fi
# support and opens its first scanner by the bare backend name.
WIFI_CAPABLE = bundle.wifi_capable()
USB_DEVICE = f"{BACKEND}:usb" if WIFI_CAPABLE else BACKEND
# The ScanSnaps in SANE's fujitsu.conf that scan both sides of a sheet at once
# (not the iX100 and SV600), by USB vendor and product ID
USB_IDS = {
    "S500": "0x04c5 0x10fe",
    "S500M": "0x04c5 0x1135",
    "S510": "0x04c5 0x1155",
    "S510M": "0x04c5 0x116f",
    "S1500": "0x04c5 0x11a2",
    "iX500": "0x04c5 0x132b",
    "iX500EE": "0x04c5 0x13f3",
    "iX1300": "0x04c5 0x162c",
    "iX1400": "0x04c5 0x1630",
    "iX1500": "0x04c5 0x159f",
    "iX1600": "0x04c5 0x1632",
    "iX2400": "0x05ca 0x03e3",
}
USB_LINES = tuple(f"usb {ids}" for ids in USB_IDS.values())
# The configuration's lines, as write_config writes them. With the scanner's
# hardware address, the backend sends this Mac's HostID and the password to no
# other device, and the app can follow the scanner to a new IP address. Up to
# 0.1.10 the address was in a comment (OLD_MAC_LINE), which SANE skips.
WIFI_LINE = re.compile(r"^wifi\s+(\S+)\s*$", re.MULTILINE)
HOSTID_LINE = re.compile(r"^option wifi-hostid\s+(\S+)\s*$", re.MULTILINE)
PASSWORD_LINE = re.compile(r"^option wifi-password\s+(\S+)\s*$", re.MULTILINE)
MAC_LINE = re.compile(r"^option wifi-scanner-mac\s+(\S+)\s*$", re.MULTILINE)
OLD_MAC_LINE = re.compile(r"^# scanner\s+(\S+)\s*$", re.MULTILINE)
MAC = re.compile(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}", re.IGNORECASE)
PAGE_PATTERN = "page%04d.tif"
EXIT_NO_DOCS = 7  # scanimage: the feeder is empty
STDERR_TAIL = 20  # lines of scanimage stderr logged on failure
# Every side in color and whole, backing included, at the scanner's 300 dpi:
# sheet.py finds the sheet, pages.py drops blank sides and chooses how each
# is stored.
# SANE's own crop (--swcrop) places a faint leading edge millimeters inside
# the paper.
# By default, the fujitsu backend scans a US Letter area at the scanner's
# top resolution (init_user in backend/fujitsu.c), which cuts off longer
# paper. The backend clamps the requested page height to the scanner's
# maximum (sanei_constrain_value), and the scan area height follows it.
SCAN_OPTIONS = [
    "--source",
    "ADF Duplex",
    "--mode",
    "Color",
    "--format=tiff",
    "--resolution",
    "300",
    "--page-height",
    "10000",
]
HOSTID_MAX = 2**64 - 1
PASSWORD_MAX = 16  # characters; the backend's VENS_PASSWORD_MAX
# scanimage cancels the scan on SIGINT, ends the job and releases the
# scanner; this long is allowed for that
CANCEL_WAIT = 10  # seconds
CANCELLED = "Canceled"
# scanimage's messages (sane_strstatus) for the failures a user can fix
BUSY = "Device busy"
REFUSED = "Access to resource has been denied"
REFUSED_MESSAGE = "Scanner refused this Mac or the scanner password"
# The same for failures during a scan, and what to tell of each
FAILURES = {
    "Document feeder jammed": "Paper jam: open the scanner's cover and take the paper out",
    "Scanner cover is open": "The scanner's cover is open: close it",
    "Error during device I/O": (
        "Lost the connection to the scanner: check that it is on and connected"
    ),
}
BUSY_MESSAGE = (
    "Scanner busy: quit ScanSnap Home and its menu bar item, or wait a minute"
)


class ScanError(Exception):
    """A problem the user can fix. The message says what is wrong, and how to
    fix it when that is the same in the app and on the command line; for
    the subclasses below, each of them says how."""


class NotSetUp(ScanError):
    """No scanner is set up."""


class NotFound(NotSetUp):
    """No scanner answered the search to set one up."""


class NotConfirmed(NotSetUp):
    """Scanners answered (found), but none names this Mac: the user must say
    which one to use."""

    def __init__(self, message: str, found: Sequence[discovery.Found] = ()):
        super().__init__(message)
        self.found = tuple(found)


class Refused(ScanError):
    """The scanner refused the password or the HostID."""


class Busy(ScanError):
    """Another program is using the scanner."""


class NoPaper(ScanError):
    """The feeder was empty."""


class MissingTesseract(ScanError):
    """Tesseract is not installed, or does not run."""


class MissingLanguages(ScanError):
    """Tesseract lacks the data of a language to read."""


class BadConfiguration(ScanError):
    """The scanner configuration exists but cannot be used."""


class ScanStopped(ScanError):
    """Scanning failed after some sides were complete; pages holds them."""

    def __init__(self, message: str, pages: list[Path]):
        super().__init__(message)
        self.pages = pages


class ScanCancelled(ScanStopped):
    def __init__(self, pages: list[Path]):
        super().__init__(CANCELLED, pages)


@dataclass(frozen=True)
class Scanner:
    host: str  # IPv4 address; the backend speaks IPv4 only
    hostid: int
    password: str | None = field(default=None, repr=False)  # None: the default
    mac: str | None = None  # the scanner's hardware address, when known

    def __post_init__(self):
        try:
            address = ipaddress.IPv4Address(self.host)
        except ValueError as e:
            raise ScanError(f"Scanner address must be IPv4: {e}") from e
        object.__setattr__(self, "host", str(address))  # as the config file spells it
        if not 0 < self.hostid <= HOSTID_MAX:
            raise ScanError(f"HostID must be between 1 and 0x{HOSTID_MAX:x}")
        if self.mac is not None:
            if not MAC.fullmatch(self.mac):
                raise ScanError(
                    "The scanner's hardware address must be like 00:00:5e:00:53:99"
                )
            object.__setattr__(self, "mac", self.mac.lower())  # as discovery has it
        if self.password is not None and not re.fullmatch(
            rf"[!-~]{{1,{PASSWORD_MAX}}}", self.password
        ):
            raise ScanError(
                f"Password must be 1 to {PASSWORD_MAX} printable characters without spaces"
            )


def scansnap_home_hostid() -> int | None:
    """The HostID ScanSnap Home paired a Wi-Fi scanner with on this Mac;
    None when it never did."""
    try:
        with open(SCANSNAP_HOME_SETTINGS, "rb") as f:
            settings = plistlib.load(f)
        scanners = list(settings.get("Common", {}).get("Wifi Connected Scanner", []))
    except FileNotFoundError:
        return None  # ScanSnap Home was never here
    except (OSError, ValueError, ExpatError, AttributeError, TypeError) as e:
        log.warning("cannot read ScanSnap Home's settings: %s", type(e).__name__)
        return None
    for scanner in scanners:
        try:
            hostid = int(scanner.get("AutoConnectInfo_ScannerInfo", {}).get("HostID"))
        except (ValueError, AttributeError, TypeError):
            continue  # this entry is not as ScanSnap Home writes it
        if hostid:
            return hostid
    return None


def write_config(scanner: Scanner | None) -> Path:
    """Write the SANE configuration for this Wi-Fi scanner (None: for a
    scanner on USB only), readable by the owner only, and return its
    file."""
    return _write_config(CONFIG_DIR, scanner)


def environment() -> dict[str, str]:
    """Stock SANE logs unknown options, including Wi-Fi passwords."""
    directory = CONFIG_DIR
    if not WIFI_CAPABLE:
        directory = CONFIG_DIR.with_name("usb.d")
        _write_config(directory, None)
    return bundle.sane_environment(directory)


def _write_config(directory: Path, scanner: Scanner | None) -> Path:
    files.private_dir(directory)
    lines = list(USB_LINES)
    if scanner is not None:
        lines.append(f"option wifi-hostid 0x{scanner.hostid:016x}")
        if scanner.password:
            lines.append(f"option wifi-password {scanner.password}")
        if scanner.mac:
            lines.append(f"option wifi-scanner-mac {scanner.mac}")
        lines.append(f"wifi {scanner.host}")
    conf = directory / f"{BACKEND}.conf"
    files.replace_file(conf, ("\n".join(lines) + "\n").encode(), files.PRIVATE_FILE)
    files.replace_file(
        directory / "dll.conf", f"{BACKEND}\n".encode(), files.PRIVATE_FILE
    )
    return conf


def configured() -> Scanner | None:
    """The Wi-Fi scanner configured, as the backend reads it: with the
    hardware address only from a line that counts (_mac_counts). None when
    there is no configuration or it is for USB only. Raises BadConfiguration,
    naming the file, when it cannot be read or names no scanner this program
    can use."""
    conf = CONFIG_DIR / f"{BACKEND}.conf"
    try:
        text = conf.read_text()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as e:
        raise BadConfiguration(f"{conf}: {e}") from e
    return _parsed(conf, text, MAC_LINE.search(text) if _mac_counts(text) else None)


def _mac_counts(text: str) -> bool:
    """Whether the backend takes the hardware address in a configuration: its
    options are for the wifi lines after them."""
    host, mac = WIFI_LINE.search(text), MAC_LINE.search(text)
    return host is not None and mac is not None and mac.start() < host.start()


def _parsed(conf: Path, text: str, mac: re.Match | None) -> Scanner | None:
    lines = {
        "host": WIFI_LINE.search(text),
        "hostid": HOSTID_LINE.search(text),
        "password": PASSWORD_LINE.search(text),
        "mac": mac,
    }
    if not (lines["host"] or lines["hostid"]):
        return None  # for USB only
    try:
        if not (lines["host"] and lines["hostid"]):
            raise ScanError("it has no wifi line or no wifi-hostid option")
        try:
            hostid = int(lines["hostid"].group(1), 0)
        except ValueError as e:
            raise ScanError(f"wifi-hostid: {e}") from e
        return Scanner(
            **{name: match.group(1) for name, match in lines.items() if match}
            | {"hostid": hostid}
        )
    except ScanError as e:
        raise BadConfiguration(f"{conf}: {e}") from e


def device(scanner: Scanner) -> str:
    """scanner's SANE device name."""
    return DEVICE_PREFIX + scanner.host


def ensure_config() -> None:
    """A configuration that finds a scanner on USB: written where there is
    none, and written anew where the backend would miss a part of it: one from
    an earlier version (without all of the USB lines, or with OLD_MAC_LINE), or
    with the MAC_LINE after the wifi line that it is for. One that cannot be
    written anew (its folder is a link, the disk is full) is used as it is.
    Raises BadConfiguration for a configuration that cannot be used."""
    conf = CONFIG_DIR / f"{BACKEND}.conf"
    if not conf.exists():
        write_config(None)
        return
    try:
        text = conf.read_text()
    except (OSError, UnicodeDecodeError) as e:
        raise BadConfiguration(f"{conf}: {e}") from e
    mac = MAC_LINE.search(text) or OLD_MAC_LINE.search(text)
    if (mac and not _mac_counts(text)) or not set(USB_LINES) <= set(text.splitlines()):
        before = _parsed(conf, text, mac)
        try:
            write_config(before)
        except OSError as e:
            _warn_not_updated(conf, e.strerror or str(e))


@functools.cache  # found again at each of the app's attempts to connect
def _warn_not_updated(conf: Path, why: str) -> None:
    log.warning("cannot bring %s up to date: %s", conf, why)


@dataclass(frozen=True)
class Model:
    """A scanner model, and what scanning with it needs beyond
    SCAN_OPTIONS."""

    # as the scanner gives it (SANE_Device.model, or the Wi-Fi backend's
    # scanner-model option); None: it did not say
    name: str | None
    options: tuple[str, ...] = ()  # scanimage options
    # With backing only beside the paper, keep the full length.
    backing_beside: bool = False

    def __str__(self) -> str:
        known = "" if self.name in MODELS else " (not a known model)"
        options = " ".join(self.options) or "no options of its own"
        backing = ", backing beside the sheet" if self.backing_beside else ""
        return f"{self.name or 'not named'}{known}: {options}{backing}"


# What is known of each model, by name. Only what was seen on that model
# goes here.
MODELS = {
    model.name: model
    for model in (
        # S1500M over USB with Homebrew's SANE (2026-12-13): each scan
        # spans 876 mm unless --ald enables automatic length detection.
        # With --ald the scan starts on paper and ends a few mm past it.
        # --swcrop cut 4.7 mm off a front's top and 25 mm off a back's bottom.
        Model("ScanSnap S1500", ("--ald=yes",), backing_beside=True),
        # over Wi-Fi with this project's SANE: its scan shows the backing
        # before and after the sheet
        Model("ScanSnap iX500"),
    )
}


def model_named(name: str | None, has_auto_length: bool) -> Model:
    """How to scan with the model called name (None: the scanner did not
    say). A model not in MODELS scans like the S1500, the one known to need
    more than SCAN_OPTIONS: with auto length detection when the backend has
    it for the scanner (has_auto_length: its "ald" option), cropped as if
    without overscan."""
    known = MODELS.get(name)
    if known is not None:
        return known if has_auto_length else replace(known, options=())
    return Model(name, ("--ald=yes",) if has_auto_length else (), backing_beside=True)


@dataclass(frozen=True)
class Target:
    """The scanner to scan with."""

    device_name: str  # SANE's name for it, for scanimage
    model: Model


QUIT_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


@contextlib.contextmanager
def defer_interrupts():
    """Let the CLI obtain the child handle before it has to cancel it."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    pending = False

    def remember(signum, frame):
        nonlocal pending
        pending = True

    deferred = []
    try:
        for stop in QUIT_SIGNALS:
            if signal.getsignal(stop) is signal.default_int_handler:
                signal.signal(stop, remember)
                deferred.append(stop)
        yield
    finally:
        for stop in deferred:
            signal.signal(stop, signal.default_int_handler)
    if pending:
        raise KeyboardInterrupt


def scan(out_dir: Path, target: Target) -> list[Path]:
    """Scan every sheet in the feeder of the scanner target into out_dir;
    return the page files in order. Raises ScanStopped, with the complete
    sides, if scanning fails or is canceled after some sides."""
    if not SCANIMAGE.exists():
        raise ScanError(
            f"{SCANIMAGE} not found; build SANE first (see docs/DEVELOPMENT.md)"
        )
    process = None
    try:
        with defer_interrupts():
            process = subprocess.Popen(
                [
                    str(SCANIMAGE),
                    "-d",
                    target.device_name,
                    *SCAN_OPTIONS,
                    *target.model.options,
                    f"--batch={out_dir / PAGE_PATTERN}",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                env={**os.environ, **environment()},
                process_group=0,
            )
        _, stderr = process.communicate()
    except KeyboardInterrupt:
        if process is None:
            raise
        cancel(process)
        pages = completed_sides(out_dir)
        if not pages:
            raise
        raise ScanCancelled(pages) from None
    pages = completed_sides(out_dir)
    log.info("scanimage exit status %d, %d sides", process.returncode, len(pages))
    said = stderr.strip().splitlines()
    if process.returncode not in (0, EXIT_NO_DOCS):
        log.warning("scanimage said:\n%s", "\n".join(said[-STDERR_TAIL:]))
    elif said:
        log.debug("scanimage said:\n%s", "\n".join(said))
    if process.returncode == EXIT_NO_DOCS and not pages:
        raise NoPaper("No paper in the scanner")
    if process.returncode in (0, EXIT_NO_DOCS):
        return pages
    if BUSY in stderr:
        if not pages:
            raise Busy(BUSY_MESSAGE)
        message = BUSY_MESSAGE
    elif REFUSED in stderr:
        if not pages:
            raise Refused(REFUSED_MESSAGE)
        message = REFUSED_MESSAGE
    else:
        message = failure_message(said)
    if pages:
        raise ScanStopped(message, pages)
    raise ScanError(message)


def failure_message(said: list[str]) -> str:
    """What to tell of a scan that failed, from the lines scanimage wrote."""
    for text, message in FAILURES.items():
        if any(text in line for line in said):
            return message
    # after an error, scanimage only counts the pages it finished
    reasons = [line for line in said if not line.startswith("Batch terminated")]
    return f"Scanning failed: {(reasons or ['no message'])[-1]}"


def completed_sides(out_dir: Path) -> list[Path]:
    # scanimage renames a side to its page name only once it is complete.
    return sorted(out_dir.glob("page*.tif"))


def cancel(process: subprocess.Popen) -> None:
    """Stop scanimage as Ctrl-C does, once: a second SIGINT makes it abort
    before it ends the job. Killed if it takes longer than CANCEL_WAIT, or on
    another Ctrl-C here."""
    try:
        process.send_signal(signal.SIGINT)
        process.communicate(timeout=CANCEL_WAIT)  # keeps draining stderr
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        process.kill()
        process.wait()
