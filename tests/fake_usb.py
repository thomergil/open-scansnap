"""A ScanSnap iX500 on USB, as SANE's fujitsu backend sees it: enough SCSI to
attach it, and the commands that set up its Wi-Fi (AGENTS.md, "USB Wi-Fi
setup"). Nothing here comes from a scanner but INQUIRY and VPD (fake_ix500):
the setup replies follow the layouts of ScanSnap Home's Wi-Fi tool, with made-up
contents. Where a real scanner's answer is not known the fake is strict: what
it does not expect goes into Scanner.malformed and is refused.

The backend runs in a process of its own (run), where fake_libusb.c takes the
place of libusb; the real one is never loaded, so no real scanner is found."""

import contextlib
import functools
import json
import os
import shutil
import socketserver
import struct
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHIM_SOURCE = Path(__file__).with_name("fake_libusb.c")
LIBUSB = "libusb-1.0.0.dylib" if sys.platform == "darwin" else "libusb-1.0.so.0"
LIBRARY_PATH = "DYLD_LIBRARY_PATH" if sys.platform == "darwin" else "LD_LIBRARY_PATH"
VENDOR, PRODUCT = 0x04C5, 0x132B  # fake_libusb.c's
# libusb's errors: another program has the scanner; on macOS the first
ERROR_ACCESS, ERROR_BUSY = -3, -6

COMMAND_LEN, COMMAND_CODE, CDB_AT = 31, 0x43, 0x13
STATUS_LEN, STATUS_AT = 13, 9
GOOD, CHECK_CONDITION = 0, 2
INQUIRY, REQUEST_SENSE, MODE_SENSE, HW_STATUS = 0x12, 0x03, 0x1A, 0xC2
SEND_DIAGNOSTIC, RECEIVE_DIAGNOSTIC = 0x1D, 0x1C
READS = {INQUIRY, REQUEST_SENSE, MODE_SENSE, HW_STATUS, RECEIVE_DIAGNOSTIC}
WRITES = {SEND_DIAGNOSTIC, 0x24, 0x2A, 0x15}  # with SET WINDOW, SEND, MODE SELECT
INVALID_FIELD = bytes([0xF0, 0, 5, 0, 0, 0, 0, 10, 0, 0, 0, 0, 0x24, 0, 0, 0, 0, 0])

NETWORK_COMMAND = b"SETUP NET CMD   "
SESSION_BUSY = 0x81
DONE, PENDING, SESSION_LOST, REFUSED = 0x00, 0x01, 0x83, 0x7F
REFUSED_SHARED = 0x1004  # the result of a WEP join as SHARED
OP_NETWORKS_OLD, OP_CURRENT_OLD, OP_NETWORKS, OP_CURRENT = 3, 4, 6, 7
OP_VERSION, OP_JOIN = 0x0A, 0x1006
NEW_COMMANDS = b"01.03"  # from this version on, not the old ones
SIZES = {  # bytes of data each command asks for
    OP_NETWORKS_OLD: 0x788,
    OP_CURRENT_OLD: 0x248,
    OP_NETWORKS: 0x788,
    OP_CURRENT: 0x230,
    OP_VERSION: 0x10,
}
JOIN_LEN = 0xF8
TABLE = "aQweSrTywuIoppAsFdfGuhjkslZxCcvBAnmqNweRstyuNiopaAsdPfghajKlPzxc"


def key_of(passphrase: str) -> str:
    """The passphrase as the scanner takes it."""
    return "".join(
        f"{ord(t) + ord(c) + 11:03d}" for t, c in zip(TABLE, passphrase, strict=False)
    )


@dataclass
class Network:
    name: str
    security: str
    encryption: str
    signal: int


@dataclass
class Scanner:
    """Shared state; tests set it before and read it after."""

    inquiry: bytes
    vpd: bytes
    plugged_in: bool = True
    claim_error: int = 0  # libusb's answer to a program that wants the scanner
    unplugged_once_claimed: bool = False
    hostids: list[int] = field(default_factory=list)
    hostid_table: bytes | None = None  # sent instead of the one for hostids
    refuses_hostid: bool = False
    version: bytes = b"02.02"  # empty: the command fails
    networks: list[Network] = field(default_factory=list)
    current: tuple[bool, str, str] = (False, "", "")  # connected, address, name
    session_busy: bool = False
    refuses_shared: bool = False
    pending: int = 0  # replies to network commands that still say "ask again"
    lose_session: bool = False  # before the next command, once
    in_session: bool = False
    setup: list[bytes] = field(default_factory=list)  # setup commands, in order
    joined: list[tuple[str, str, str, str]] = field(
        default_factory=list
    )  # name, security, encryption, key of each join command
    malformed: list[str] = field(default_factory=list)


def text_at(data: bytes, start: int, size: int) -> str:
    return data[start : start + size].split(b"\0")[0].decode()


def put(data: bytearray, at: int, value: bytes) -> None:
    data[at : at + len(value)] = value


class Transport(socketserver.BaseRequestHandler):
    """The requests of fake_libusb.c, from one process."""

    def setup(self) -> None:
        self.scanner: Scanner = self.server.scanner
        self.cdb = b""
        self.reply: bytes | None = None  # data the next read takes
        self.status = GOOD
        self.diagnostic = b""  # what RECEIVE DIAGNOSTIC RESULTS will read

    def exactly(self, size: int) -> bytes:
        data = b""
        while len(data) < size:
            part = self.request.recv(size - len(data))
            if not part:
                raise EOFError
            data += part
        return data

    def handle(self) -> None:
        with contextlib.suppress(EOFError, ConnectionError):
            while True:
                what, size = struct.unpack(">cI", self.exactly(5))
                status, data = self.answer(what, self.exactly(size))
                self.request.sendall(struct.pack(">iI", status, len(data)) + data)

    def answer(self, what: bytes, data: bytes) -> tuple[int, bytes]:
        if what == b"L":
            return int(self.scanner.plugged_in), b""
        if what == b"C":
            s = self.scanner
            s.plugged_in = not s.unplugged_once_claimed
            return s.claim_error, b""
        if what == b"W":
            self.write(data)
            return 0, b""
        (size,) = struct.unpack(">I", data)
        if self.reply is not None:
            taken, self.reply = self.reply[:size], None
            return 0, taken
        status = bytearray(STATUS_LEN)
        status[0], status[STATUS_AT] = ord("S"), self.status
        return 0, bytes(status)

    def write(self, data: bytes) -> None:
        if len(data) == COMMAND_LEN and data[0] == COMMAND_CODE:
            self.cdb, self.status = data[CDB_AT:], GOOD
            if self.cdb[0] in READS:
                self.reply = self.read_command()
            return
        if self.cdb[0] not in WRITES:
            self.scanner.malformed.append(f"data for command 0x{self.cdb[0]:02x}")
        if self.cdb[0] == SEND_DIAGNOSTIC:
            if struct.unpack(">H", self.cdb[3:5])[0] != len(data):
                self.scanner.malformed.append("SEND DIAGNOSTIC length")
            self.diagnostic = self.diagnose(data)

    def read_command(self) -> bytes:
        s = self.scanner
        op = self.cdb[0]
        if op == INQUIRY:
            return s.vpd if self.cdb[1] & 1 else s.inquiry
        if op == REQUEST_SENSE:
            return INVALID_FIELD
        if op == MODE_SENSE:  # no mode pages
            self.status = CHECK_CONDITION
            return b""
        if op == HW_STATUS:
            return bytes(12)
        if s.pending and s.setup[-1:] == [NETWORK_COMMAND]:
            s.pending -= 1
            return bytes([PENDING])
        return self.diagnostic

    def diagnose(self, data: bytes) -> bytes:
        """The reply to a SEND DIAGNOSTIC command."""
        s = self.scanner
        command, rest = data[:16], data[16:]
        if command == b"GET DEVICE ID   ":
            return bytes(10)
        s.setup.append(command)
        if command == b"SETUP NET START ":
            s.in_session = not s.session_busy
            return bytes([SESSION_BUSY if s.session_busy else DONE])
        if command == b"SETUP NET END   ":
            s.in_session = False
            return bytes([DONE])
        if command == NETWORK_COMMAND:
            return self.network_command(rest)
        table = s.hostid_table
        if table is None:
            table = bytes([len(s.hostids)]) + bytes(7)
            table += b"".join(struct.pack(">Q8x", hostid) for hostid in s.hostids)
        if command == b"GET HOSTID LEN  ":
            return struct.pack(">I", 8 + 16 * len(s.hostids))
        if command == b"GET HOSTID DATA ":
            return table
        if command == b"CLR HOSTID ADATA":
            s.hostids = []
            return bytes(2)
        if command == b"REG HOSTID DATA " and len(rest) == 16 and not any(rest[8:]):
            if s.refuses_hostid:
                return bytes([REFUSED, 0])
            s.hostids.append(struct.unpack(">Q", rest[:8])[0])
            return bytes([0x80, 0])  # success, as 0 is
        s.malformed.append(repr(data))
        return bytes([REFUSED, 0])

    def network_command(self, rest: bytes) -> bytes:
        s = self.scanner
        if s.lose_session:
            s.lose_session = s.in_session = False
        if not s.in_session:
            return bytes([SESSION_LOST])
        length, zero = struct.unpack(">HH", rest[:4])
        op, result, offset, size = struct.unpack("<4I", rest[4:20])
        payload = rest[20:]
        sets = op == OP_JOIN
        if (
            (zero, result, offset) != (0, 0, 0)
            or length != 16 + len(payload)
            or size != (JOIN_LEN if sets else SIZES.get(op))
            or len(payload) != (JOIN_LEN if sets else 0)
        ):
            s.malformed.append(f"network command 0x{op:x}: {rest[:20].hex()}")
            return bytes([REFUSED])
        result, data = self.join(payload) if sets else (0, self.network_data(op, size))
        if data is None:
            return bytes([REFUSED])
        return struct.pack("<B3x4I", DONE, op, result, 0, size) + data

    def network_data(self, op: int, size: int) -> bytes | None:
        s = self.scanner
        data = bytearray(size)
        if op == OP_VERSION:
            if not s.version:
                return None
            put(data, 0, s.version)
        elif (op in (OP_NETWORKS, OP_CURRENT)) != (s.version >= NEW_COMMANDS):
            s.malformed.append(f"network command 0x{op:x} at version {s.version!r}")
            return None
        elif op in (OP_NETWORKS_OLD, OP_NETWORKS):
            put(data, 0, struct.pack("<I", len(s.networks)))
            for i, network in enumerate(s.networks):
                at = 8 + i * 0x3C
                put(data, at, network.name.encode())
                put(data, at + 0x24, network.security.encode())
                put(data, at + 0x2C, network.encryption.encode())
                put(data, at + 0x34, struct.pack("<i", network.signal))
        else:
            name, address, connected = (
                (0xB8, 0x1A8, 0x74) if op == OP_CURRENT else (0x4C, 0x1BC, 0x244)
            )
            put(data, connected, struct.pack("<H", s.current[0]))
            put(data, address, s.current[1].encode())
            put(data, name, s.current[2].encode())
        return bytes(data)

    def join(self, payload: bytes) -> tuple[int, bytes]:
        s = self.scanner
        name, security = text_at(payload, 0, 0x24), text_at(payload, 0x24, 8)
        encryption, key = text_at(payload, 0x2C, 8), text_at(payload, 0x34, 0xC4)
        s.joined.append((name, security, encryption, key))
        refused = s.refuses_shared and security == "SHARED"
        return REFUSED_SHARED if refused else 0, b""


@functools.cache
def shim() -> tempfile.TemporaryDirectory | None:
    """The folder of the built fake_libusb.c, removed when the tests end; None
    where it cannot be built."""
    compiler, pkg_config = shutil.which("cc"), shutil.which("pkg-config")
    if not compiler or not pkg_config:
        return None
    flags = subprocess.run(
        [pkg_config, "--cflags", "libusb-1.0"],
        capture_output=True,
        text=True,
        check=False,
    )
    if flags.returncode:
        return None
    folder = tempfile.TemporaryDirectory(prefix="fake-libusb-")
    subprocess.run(
        [compiler, "-shared", "-fPIC", "-Wall", "-Wextra", "-Werror"]
        + [
            *flags.stdout.split(),
            str(SHIM_SOURCE),
            "-o",
            str(Path(folder.name) / LIBUSB),
        ],
        check=True,
    )
    return folder


class _TCP(socketserver.ThreadingTCPServer):
    daemon_threads = True


@dataclass
class Outcome:
    values: list  # one per step: what it gave, or {"error": SANE status}
    log: str  # the backend's debug output


def run(scanner: Scanner, config: Path, steps: list[list], debug: int = 0) -> Outcome:
    """Take steps through libsane, in a process whose USB has only scanner.
    config is the folder of fujitsu.conf. A step is ["open", name],
    ["read", option], ["write", option, text], ["has", option] or ["close"];
    all but the first use the scanner opened last."""
    with _TCP(("127.0.0.1", 0), Transport) as server:
        server.scanner = scanner
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        try:
            child = subprocess.run(
                [sys.executable, __file__, str(config)],
                input=json.dumps(steps),
                capture_output=True,
                text=True,
                check=False,
                timeout=60,
                env={
                    **os.environ,
                    "PYTHONPATH": str(ROOT),
                    LIBRARY_PATH: shim().name,
                    "FAKE_USB_PORT": str(server.server_address[1]),
                    "SANE_DEBUG_FUJITSU": str(debug),
                },
            )
        finally:
            server.shutdown()
    if child.returncode:
        raise AssertionError(f"exit {child.returncode}: {child.stderr[-2000:]}")
    return Outcome(json.loads(child.stdout), child.stderr)


def _take(steps: list[list], config: Path) -> list:
    """run's steps, in its process."""
    from openscansnap import sane, saneapi

    sane.CONFIG_DIR = config
    library = saneapi.Library()
    device = None
    values = []
    for what, *arguments in steps:
        try:
            if what == "open":
                device = library.open(*arguments)
                values.append(None)
            else:
                method = {"read": "read_text", "write": "write_text"}.get(what, what)
                values.append(getattr(device, method)(*arguments))
        except saneapi.SaneError as e:
            values.append({"error": e.status})
    library.exit()
    return values


if __name__ == "__main__":
    json.dump(_take(json.load(sys.stdin), Path(sys.argv[1])), sys.stdout)
