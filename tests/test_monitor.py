"""MONITOR commands and member updates share one ordered subscription list."""

import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

from chatujmegw import monitor
from chatujmegw.models import ChannelMember

from .helpers import add_channel, make_logged_inst, sent


class TestMonitor(unittest.TestCase):
    def setUp(self):
        self.sess = make_logged_inst("Local")
        self.room = add_channel(self.sess, 15)
        self.user = ChannelMember()
        self.user.nick = "Guest"
        self.user.sex = "boys"

    def replies(self):
        payload = sent(self.sess)
        self.sess.socket.sent = b""
        return [line.split(" ", 1)[1] for line in payload.splitlines()]

    def test_initial_status_list_remove_and_clear(self):
        self.room.members.append(self.user)
        self.sess.feed("MONITOR + :guest,Offline,GUEST,Another\r\nMONITOR L\r\n")
        self.assertEqual(self.replies(), [
            "730 Local :Guest!Guest@boys", "731 Local :Offline,Another",
            "732 Local :Guest,Offline,Another", "733 Local :End of MONITOR list",
        ])
        self.sess.feed("MONITOR - guest,ANOTHER\r\nMONITOR S\r\n")
        self.assertEqual(self.replies(), ["731 Local :Offline"])
        self.sess.feed("MONITOR C\r\nMONITOR L\r\nMONITOR S\r\n")
        self.assertEqual(self.replies(), ["733 Local :End of MONITOR list"])

    def test_leaving_last_shared_room_reports_one_offline_transition(self):
        self.sess.feed("MONITOR + Guest\r\n")
        self.assertEqual(self.replies(), ["731 Local :Guest"])
        self.room.members.append(self.user)
        other = add_channel(self.sess, 22)
        other.members.append(self.user)
        monitor.refresh(self.sess)
        monitor.refresh(self.sess)
        self.room.members.clear()
        monitor.refresh(self.sess)
        self.assertEqual(self.replies(), ["730 Local :Guest!Guest@boys"])
        self.sess.channels.remove(other)
        monitor.refresh(self.sess)
        monitor.refresh(self.sess)
        self.assertEqual(self.replies(), ["731 Local :Guest"])

    def test_limit_and_packing_preserve_whole_targets(self):
        names = [f"Member{index:04d}" for index in range(100)]
        for start in range(0, 100, 25):
            batch = ",".join(names[start:start + 25])
            self.sess.feed(f"MONITOR + {batch}\r\n")
        self.replies()
        self.sess.feed("MONITOR + member0000,Extra1,Extra2\r\nMONITOR L\r\n")
        replies = self.replies()
        self.assertEqual(replies[0], "734 Local 100 Extra1,Extra2 :Monitor list is full")
        self.assertEqual(replies[-1], "733 Local :End of MONITOR list")
        self.assertGreater(len(replies[1:-1]), 1)
        self.assertEqual([nick for row in replies[1:-1] for nick in row.split(" :")[1].split(",")], names)

    def test_invalid_targets_do_not_consume_slots(self):
        self.sess.feed("MONITOR + bad!mask@host,*,#15,GoodName\r\nMONITOR L\r\n")
        self.assertEqual(self.replies(), [
            "731 Local :GoodName", "732 Local :GoodName", "733 Local :End of MONITOR list",
        ])

    def test_refresh_cannot_overtake_initial_reply(self):
        captured = threading.Event()
        resume = threading.Event()
        snapshot = monitor.visible_users

        def slow_snapshot(sess):
            users = snapshot(sess)
            captured.set()
            resume.wait(2)
            return users

        with mock.patch.object(monitor, "visible_users", side_effect=slow_snapshot), \
                ThreadPoolExecutor(max_workers=2) as pool:
            subscription = pool.submit(self.sess.feed, "MONITOR + Guest\r\n")
            self.assertTrue(captured.wait(2))
            self.room.members.append(self.user)
            refresh = pool.submit(monitor.refresh, self.sess)
            resume.set()
            subscription.result(timeout=2)
            refresh.result(timeout=2)
        self.assertEqual(self.replies(), ["731 Local :Guest", "730 Local :Guest!Guest@boys"])
