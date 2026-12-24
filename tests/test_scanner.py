"""Which scanner the app uses: set up from the search, followed to a new
address, given a password."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from openscansnap import discovery, sane, scanner

OURS, THEIRS = 0x00005E0053010000, 0x0011223344550000


def found(host, mac, hostid=None):
    return discovery.Found(host=host, model="iX500", mac=mac, hostid=hostid, serial="X")


class ScannerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for patcher in (
            mock.patch.object(sane, "CONFIG_DIR", Path(tmp.name) / "sane.d"),
            mock.patch.object(scanner, "this_hostid", return_value=OURS),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def search_finds(self, *scanners):
        patcher = mock.patch.object(discovery, "find", return_value=list(scanners))
        patcher.start()
        self.addCleanup(patcher.stop)

    def answers(self, scanner):
        """What answers at any address asked; None: nothing."""
        patcher = mock.patch.object(discovery, "ask", return_value=scanner)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_set_up_takes_the_scanner_paired_with_this_mac(self):
        self.search_finds(
            found("10.0.0.2", "aa:aa:aa:aa:aa:aa", THEIRS),
            found("10.0.0.3", "bb:bb:bb:bb:bb:bb", OURS),
        )
        configured = scanner.set_up()
        self.assertEqual(
            (configured.host, configured.mac), ("10.0.0.3", "bb:bb:bb:bb:bb:bb")
        )
        self.assertEqual(configured.hostid, OURS)
        self.assertEqual(sane.configured(), configured)

    def test_the_only_scanner_is_used_whomever_it_names(self):
        for hostid in (None, THEIRS):
            with self.subTest(hostid=hostid):
                self.search_finds(found("10.0.0.2", "aa:aa:aa:aa:aa:aa", hostid))
                self.assertEqual(
                    scanner.set_up(),
                    sane.Scanner("10.0.0.2", OURS, None, "aa:aa:aa:aa:aa:aa"),
                )

    def test_of_several_scanners_none_is_adopted_unless_it_names_this_mac(self):
        for hostid in (None, THEIRS):
            with self.subTest(hostid=hostid):
                self.search_finds(
                    found("10.0.0.2", "aa:aa:aa:aa:aa:aa", hostid),
                    found("10.0.0.3", "bb:bb:bb:bb:bb:bb", hostid),
                )
                with self.assertRaisesRegex(sane.NotConfirmed, "10.0.0.2") as told:
                    scanner.set_up()
                self.assertEqual(
                    [each.host for each in told.exception.found],
                    ["10.0.0.2", "10.0.0.3"],
                )
                self.assertIsNone(sane.configured())

    def test_the_scanner_the_user_chose_is_used(self):
        chosen = found("10.0.0.2", "aa:aa:aa:aa:aa:aa")
        self.assertEqual(scanner.use(chosen), sane.configured())
        self.assertEqual(
            sane.configured(), sane.Scanner(chosen.host, OURS, None, chosen.mac)
        )
        scanner.set_password("secret")
        scanner.use(found("10.0.0.9", chosen.mac))  # the same one, moved
        self.assertEqual(sane.configured().password, "secret")
        scanner.use(found("10.0.0.3", "bb:bb:bb:bb:bb:bb"))
        self.assertIsNone(sane.configured().password)  # not sent to another

    def test_choosing_the_scanner_in_use_keeps_how_it_is_set_up(self):
        chosen = found("10.0.0.2", "aa:aa:aa:aa:aa:aa")
        for mac in (chosen.mac, None):  # None: not known until now
            with self.subTest(mac=mac):
                sane.write_config(sane.Scanner(chosen.host, THEIRS, "secret", mac))
                scanner.use(chosen)
                self.assertEqual(
                    sane.configured(),
                    sane.Scanner(chosen.host, THEIRS, "secret", chosen.mac),
                )

    def test_a_damaged_configuration_is_replaced_by_the_scanner_chosen(self):
        sane.CONFIG_DIR.mkdir(parents=True)
        (sane.CONFIG_DIR / "fujitsu.conf").write_text("wifi 10.0.0.2\n")
        chosen = found("10.0.0.2", "aa:aa:aa:aa:aa:aa")
        self.assertEqual(scanner.use(chosen), sane.configured())

    def test_set_up_by_address_notes_the_scanners_hardware_address(self):
        self.answers(found("10.0.0.2", "aa:aa:aa:aa:aa:aa"))
        chosen = scanner.set_up("10.0.0.2")  # it need not name this Mac
        self.assertEqual(chosen.mac, "aa:aa:aa:aa:aa:aa")
        self.answers(None)
        with self.assertRaisesRegex(sane.NotFound, "10.0.0.3"):
            scanner.set_up("10.0.0.3")
        self.assertEqual(sane.configured(), chosen)

    def test_nothing_found_says_what_to_check(self):
        self.search_finds()
        with self.assertRaises(sane.NotFound):
            scanner.set_up()
        self.assertIsNone(sane.configured())

    def test_search_failure_is_a_plain_message(self):
        with (
            mock.patch.object(
                discovery, "find", side_effect=OSError("No route to host")
            ),
            self.assertRaisesRegex(sane.ScanError, "Cannot search for the scanner"),
        ):
            scanner.set_up()

    def test_moved_scanner_is_followed_and_keeps_its_password(self):
        sane.write_config(sane.Scanner("10.0.0.2", OURS, "pass", "aa:aa:aa:aa:aa:aa"))
        self.search_finds(found("10.0.0.9", "aa:aa:aa:aa:aa:aa", OURS))
        moved = scanner.follow(sane.configured())
        self.assertEqual((moved.host, moved.password), ("10.0.0.9", "pass"))
        self.assertEqual(sane.configured(), moved)

    def test_scanner_still_where_it_was_is_not_moved(self):
        configured = sane.Scanner("10.0.0.2", OURS, None, "aa:aa:aa:aa:aa:aa")
        sane.write_config(configured)
        self.search_finds(
            found("10.0.0.2", "aa:aa:aa:aa:aa:aa"), found("10.0.0.5", "bb")
        )
        self.assertIsNone(scanner.follow(configured))

    def test_look_alike_does_not_win_over_the_scanner_where_it_was(self):
        # another host answering first with the scanner's hardware address
        configured = sane.Scanner("10.0.0.2", OURS, "pass", "aa:aa:aa:aa:aa:aa")
        sane.write_config(configured)
        self.search_finds(
            found("10.0.0.66", "aa:aa:aa:aa:aa:aa"),
            found("10.0.0.2", "aa:aa:aa:aa:aa:aa"),
        )
        self.assertIsNone(scanner.follow(configured))
        self.assertEqual(sane.configured(), configured)

    def test_following_searches_only_the_scanners_network(self):
        configured = sane.Scanner("10.0.0.2", OURS, None, "aa:aa:aa:aa:aa:aa")
        with mock.patch.object(discovery, "find", return_value=[]) as find:
            scanner.follow(configured)
        self.assertEqual(find.call_args.kwargs["near"], "10.0.0.2")

    def test_scanner_without_known_address_is_not_searched_for(self):
        with mock.patch.object(discovery, "find") as find:
            self.assertIsNone(scanner.follow(sane.Scanner("10.0.0.2", OURS)))
        find.assert_not_called()

    def test_hardware_address_is_learned_from_the_scanner_that_names_this_mac(self):
        sane.write_config(sane.Scanner("10.0.0.2", OURS, "pass"))
        self.answers(found("10.0.0.2", "aa:aa:aa:aa:aa:aa", OURS))
        learned = scanner.learn_mac(sane.configured())
        expected = sane.Scanner("10.0.0.2", OURS, "pass", "aa:aa:aa:aa:aa:aa")
        self.assertEqual((learned, sane.configured()), (expected, expected))

    def test_hardware_address_of_another_device_is_not_learned(self):
        """Any device can have the scanner's IP address on another network."""
        configured = sane.Scanner("10.0.0.2", OURS, "pass")
        sane.write_config(configured)
        for hostid in (None, THEIRS):
            self.answers(found("10.0.0.2", "aa:aa:aa:aa:aa:aa", hostid))
            with self.subTest(hostid=hostid), self.assertRaises(sane.NotConfirmed):
                scanner.learn_mac(configured)
        self.assertEqual(sane.configured(), configured)

    def test_nothing_is_learned_when_nothing_answers(self):
        configured = sane.Scanner("10.0.0.2", OURS)
        sane.write_config(configured)
        self.answers(None)
        self.assertIsNone(scanner.learn_mac(configured))
        with mock.patch.object(discovery, "ask", side_effect=OSError("no route")):
            self.assertIsNone(scanner.learn_mac(configured))

    def test_hardware_address_that_cannot_be_saved_is_checked_each_time(self):
        """0.1.10 used a scanner whose configuration cannot be written."""
        configured = sane.Scanner("10.0.0.2", OURS, "pass")
        sane.write_config(configured)
        with mock.patch.object(sane, "write_config", side_effect=OSError("read-only")):
            self.answers(found("10.0.0.2", "aa:aa:aa:aa:aa:aa", OURS))
            learned = scanner.learn_mac(configured)
            self.assertEqual(learned.mac, "aa:aa:aa:aa:aa:aa")
            self.answers(found("10.0.0.2", "bb:bb:bb:bb:bb:bb", THEIRS))
            with self.assertRaises(sane.NotConfirmed):
                scanner.learn_mac(sane.configured())

    def test_choosing_a_scanner_that_names_this_mac_repairs_its_hostid(self):
        """Allowed over USB after a move to a new Mac."""
        chosen = found("10.0.0.2", "aa:aa:aa:aa:aa:aa", OURS)
        for mac in (chosen.mac, None):
            with self.subTest(mac=mac):
                sane.write_config(sane.Scanner(chosen.host, THEIRS, "secret", mac))
                scanner.use(chosen)
                self.assertEqual(
                    sane.configured(),
                    sane.Scanner(chosen.host, OURS, "secret", chosen.mac),
                )

    def test_hardware_address_is_not_written_onto_a_changed_configuration(self):
        # the configuration moved to another host while the scanner was asked
        old = sane.Scanner("10.0.0.2", OURS, "pass")
        new = sane.Scanner("10.0.0.7", OURS, "pass", "bb:bb:bb:bb:bb:bb")
        sane.write_config(new)
        self.answers(found("10.0.0.2", "aa:aa:aa:aa:aa:aa", OURS))
        self.assertIsNone(scanner.learn_mac(old))
        self.assertEqual(sane.configured(), new)

    def test_automatic_set_up_keeps_a_configuration_written_meanwhile(self):
        written = sane.Scanner("10.0.0.7", OURS, "pass")

        def search(*args, **kwargs):
            sane.write_config(written)  # another process, during the search
            return [found("10.0.0.2", "aa:aa:aa:aa:aa:aa", OURS)]

        with mock.patch.object(discovery, "find", side_effect=search):
            self.assertEqual(scanner.set_up(replacing=False), written)
        self.assertEqual(sane.configured(), written)

    def test_password_is_saved_with_the_rest(self):
        sane.write_config(sane.Scanner("10.0.0.2", OURS, None, "aa:aa:aa:aa:aa:aa"))
        scanner.set_password("s3cret")
        self.assertEqual(
            sane.configured(),
            sane.Scanner("10.0.0.2", OURS, "s3cret", "aa:aa:aa:aa:aa:aa"),
        )

    def test_password_needs_a_scanner_and_a_valid_password(self):
        with self.assertRaisesRegex(sane.ScanError, "No scanner set up"):
            scanner.set_password("1234")
        sane.write_config(sane.Scanner("10.0.0.2", OURS))
        with self.assertRaisesRegex(sane.ScanError, "Password must be"):
            scanner.set_password("has space")
        self.assertIsNone(sane.configured().password)


if __name__ == "__main__":
    unittest.main()
