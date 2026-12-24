"""Check the files of a release against the app in them: the update feed and the
disk image must be signed with the key that installed apps trust.

    python check_release.py FOLDER APP

FOLDER: what is, or will be, published. APP: the signed app.
"""

import base64
import hashlib
import plistlib
import re
import sys
import tarfile
from pathlib import Path
from xml.etree import ElementTree

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from openscansnap import HOMEPAGE

# The update feed of the newest release. The key's private half is in the login
# Keychain of the Mac that signs releases; installed apps update with no other
UPDATE_FEED = f"{HOMEPAGE}/releases/latest/download/appcast.xml"
UPDATE_PUBLIC_KEY = "NfcKGFO/rbE7NQkQpTA1ADi/wZsgp9M2Vlnqa8NlaUA="
SPARKLE = "{http://www.andymatuschak.org/xml-namespaces/sparkle}"
# Sparkle 2.10.1 signs a feed with this comment at its end (SPUExtractSignedFeed.m)
SIGNATURE = re.compile(
    rb"<!-- sparkle-signatures:\nedSignature: (\S+)\nlength: (\d+)\n-->\n$"
)


def check(actual, expected, field: str) -> None:
    if actual != expected:
        raise SystemExit(f"Unexpected {field}: {actual!r}, expected {expected!r}")


def check_signature(signature: str | bytes, data: bytes, name: str) -> None:
    key = Ed25519PublicKey.from_public_bytes(base64.b64decode(UPDATE_PUBLIC_KEY))
    try:
        key.verify(base64.b64decode(signature, validate=True), data)
    except (InvalidSignature, ValueError):
        raise SystemExit(f"{name} is not signed with the update key") from None


def check_feed(feed: bytes) -> None:
    signed = SIGNATURE.search(feed)
    if not signed:
        raise SystemExit("appcast.xml is not signed")
    content = feed[: signed.start()]
    check(int(signed[2]), len(content), "length of appcast.xml")
    check_signature(signed[1], content, "appcast.xml")


def main(folder: Path, app: Path) -> None:
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    version = info["CFBundleShortVersionString"]
    dmg = folder / f"OpenScanSnap-{version}.dmg"
    source = folder / f"sane-backends-{version}-source.tar.gz"
    names = {dmg.name, f"{dmg.name}.sha256", source.name, "appcast.xml"}
    check({file.name for file in folder.iterdir()}, names, "files")

    for key, expected in (
        ("CFBundleVersion", version),
        ("SUFeedURL", UPDATE_FEED),
        ("SUPublicEDKey", UPDATE_PUBLIC_KEY),
        ("SURequireSignedFeed", True),
        ("SUVerifyUpdateBeforeExtraction", True),
    ):
        check(info.get(key), expected, key)

    feed = (folder / "appcast.xml").read_bytes()
    check_feed(feed)
    items = ElementTree.fromstring(feed).findall("./channel/item")
    check(len(items), 1, "number of updates")
    for tag, expected in (
        ("version", version),
        ("shortVersionString", version),
        ("minimumSystemVersion", info["LSMinimumSystemVersion"]),
    ):
        check(items[0].findtext(SPARKLE + tag), expected, tag)
    data = dmg.read_bytes()
    enclosure = items[0].find("enclosure")
    url = f"{HOMEPAGE}/releases/download/v{version}/{dmg.name}"
    check(enclosure.get("url"), url, "download URL")
    check(enclosure.get("length"), str(len(data)), "size of the disk image")
    check_signature(enclosure.get(f"{SPARKLE}edSignature", ""), data, dmg.name)

    checksum = f"{hashlib.sha256(data).hexdigest()}  {dmg.name}\n"
    check((folder / f"{dmg.name}.sha256").read_text(), checksum, "checksum")
    with tarfile.open(source) as archive:
        if "backend/fujitsu-vens.c" not in archive.getnames():
            raise SystemExit(f"{source.name} lacks our changes to SANE")
    print(f"Checked {dmg.name}, its signature and the update feed's")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(*map(Path, sys.argv[1:]))
