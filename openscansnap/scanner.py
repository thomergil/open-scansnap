"""Which scanner the app uses, and how to reach it: found on the network,
followed when its IP address changes, and its password when it is not the
default.

The configuration itself is sane.py's (sane.write_config); this module
decides what goes in it.
"""

import logging
import threading
from dataclasses import replace

from . import discovery, sane

log = logging.getLogger(__name__)

# Held while the configuration is read and written: the app's menu sets the
# password while its monitor thread sets the scanner up or follows it.
CONFIGURING = threading.RLock()

# Rounds of searching for the configured scanner on its network. Few: they
# run on each attempt to reach it, so a sleeping scanner that misses them
# answers a later attempt.
FOLLOW_ROUNDS = 2
NOT_FOUND = "No scanner found on this Mac's networks"


def this_hostid() -> int:
    """This Mac's HostID: the one ScanSnap Home paired with here, else the
    one it would pair with."""
    return sane.scansnap_home_hostid() or discovery.mac_hostid()


def set_up(
    host: str | None = None,
    hostid: int | None = None,
    password: str | None = None,
    *,
    replacing: bool = True,
) -> sane.Scanner:
    """Configure the scanner and return it. Without host, the only scanner on
    the network, or of several the one that names this Mac's HostID; with it,
    the one there. Without replacing, a Wi-Fi scanner configured meanwhile (by the
    command line) is kept and returned instead.
    Raises sane.NotFound when no scanner answers, sane.NotConfirmed when
    several do and none names this Mac, sane.ScanError when the search cannot run."""
    try:
        hostid = this_hostid() if hostid is None else hostid
    except OSError as e:  # no network interface
        raise sane.ScanError(f"Cannot search for the scanner: {e}") from e
    if host is None:
        scanners = search()
        found = scanners[0] if len(scanners) == 1 else choose(scanners, hostid)
    else:
        sane.Scanner(host, hostid, password)  # raises unless they are valid
        found = scanner_at(host)
        if found is None:
            raise sane.NotFound(f"No scanner answers at {host}")
    scanner = sane.Scanner(found.host, hostid, password, found.mac)
    with CONFIGURING:
        existing = None if replacing else sane.configured()
        if existing is not None:
            log.info("kept the scanner configured while searching")
            return existing
        save(scanner)
    log.info("set up the scanner at %s", scanner.host)
    return scanner


def search() -> list[discovery.Found]:
    """The scanners on this Mac's networks; raises sane.ScanError when the
    search cannot run."""
    try:
        return discovery.find()
    except OSError as e:
        raise sane.ScanError(f"Cannot search for the scanner: {e}") from e


def choose(found: list[discovery.Found], hostid: int) -> discovery.Found:
    """The scanner that names this Mac (hostid). Any other is only used when
    the user says so: it is sent this Mac's HostID and the scanner password."""
    if not found:
        raise sane.NotFound(NOT_FOUND)
    for each in found:
        if each.hostid == hostid:
            return each
    names = ", ".join(map(title, found))
    raise sane.NotConfirmed(f"Not set up with this Mac: {names}", found)


def is_ours(found: discovery.Found) -> bool:
    """Whether a scanner found on the network names this Mac."""
    try:
        return found.hostid == this_hostid()
    except OSError:
        return False


def title(found: discovery.Found) -> str:
    """How to name a scanner found on the network."""
    return f"ScanSnap {found.model} at {found.host}"


def use(found: discovery.Found) -> sane.Scanner:
    """Configure the scanner the user chose, and return it. The password set
    for the same scanner stays, and so does the HostID, unless the scanner
    names this Mac's. Raises sane.ScanError when it cannot be saved."""
    try:
        hostid = this_hostid()
    except OSError as e:
        raise sane.ScanError(f"Cannot find this Mac's hardware address: {e}") from e
    with CONFIGURING:
        try:
            before = sane.configured()
        except sane.BadConfiguration:
            before = None  # replaced
        password = None
        if before is not None and (
            before.mac == found.mac
            or (before.mac is None and before.host == found.host)
        ):
            password = before.password
            if found.hostid != hostid:
                hostid = before.hostid
        chosen = sane.Scanner(found.host, hostid, password, found.mac)
        save(chosen)
    log.info("the user chose the scanner at %s", chosen.host)
    return chosen


def follow(scanner: sane.Scanner) -> sane.Scanner | None:
    """scanner at its new IP address on its network, configured; None when
    it answers where it was, is not found elsewhere, or its hardware
    address is not known. Raises sane.ScanError when the new address
    cannot be saved."""
    if scanner.mac is None:
        return None
    same = [found for found in search_near(scanner.host) if found.mac == scanner.mac]
    if not same or any(found.host == scanner.host for found in same):
        return None
    moved = update(when_host=scanner.host, host=same[0].host)
    log.info("the scanner moved to %s", moved.host)
    return moved


def learn_mac(scanner: sane.Scanner) -> sane.Scanner | None:
    """scanner, configured without a hardware address by an earlier version,
    with that of the scanner at its address, configured; None when nothing
    answers there, or another scanner is configured meanwhile. Without the
    hardware address, whatever device has the scanner's IP address, on any
    network, would be sent the HostID and the password: so raises
    sane.NotConfirmed when what answers does not name this Mac. When it cannot
    be saved, this check is made at each connection instead."""
    found = scanner_at(scanner.host)
    if found is None:
        return None
    choose([found], scanner.hostid)
    try:
        learned = update(when_host=scanner.host, mac=found.mac)
    except sane.ScanError as e:
        log.info("cannot save the scanner's hardware address: %s", e)
        return replace(scanner, mac=found.mac)
    return learned if learned.mac == found.mac else None


def scanner_at(host: str) -> discovery.Found | None:
    try:
        return discovery.ask(host)
    except OSError as e:
        log.info("cannot ask %s: %s", host, e)
        return None


def search_near(host: str) -> list[discovery.Found]:
    """The scanners found on host's network; none when it cannot be
    searched."""
    try:
        return discovery.find(rounds=FOLLOW_ROUNDS, near=host)
    except OSError as e:
        log.info("cannot search for the scanner: %s", e)
        return []


def ensure_config() -> None:
    """sane.ensure_config, with the other writers held off; raises
    sane.ScanError when it cannot be saved."""
    with CONFIGURING:
        try:
            sane.ensure_config()
        except OSError as e:
            raise sane.ScanError(f"Cannot save the scanner configuration: {e}") from e


def set_password(password: str) -> sane.Scanner:
    """Configure password for the scanner set up; raises sane.ScanError when
    none is, the password is not one the scanner can have, or it cannot be
    saved."""
    return update(password=password)


def update(when_host: str | None = None, **changes) -> sane.Scanner:
    """The scanner set up, with changes configured; unchanged when it is no
    longer at when_host (the configuration changed while changes were
    found). Raises sane.NotSetUp when none is set up, sane.ScanError when
    the changes cannot be saved."""
    with CONFIGURING:
        configured = sane.configured()
        if configured is None:
            raise sane.NotSetUp("No scanner set up")
        if when_host is not None and configured.host != when_host:
            return configured
        changed = replace(configured, **changes)
        save(changed)
        return changed


def save(scanner: sane.Scanner) -> None:
    """Configure scanner; raises sane.ScanError when it cannot be saved."""
    with CONFIGURING:
        try:
            sane.write_config(scanner)
        except OSError as e:
            raise sane.ScanError(f"Cannot save the scanner configuration: {e}") from e
