from unittest import mock

import requests
from django.test import SimpleTestCase

from base import alerts

SET = {"NTFY_URL": "http://ntfy", "NTFY_TOPIC": "site", "NTFY_TOKEN": "tk_made_up"}


class AlertTests(SimpleTestCase):
    def send(self, *args, env=SET, **kwargs):
        with mock.patch.dict("os.environ", env), mock.patch("base.alerts.requests.post") as post:
            self.post = post
            return alerts.send(*args, **kwargs)

    def test_posts_to_the_topic_with_the_token(self):
        self.assertTrue(self.send("Message from 李雷", "hi\nthere", path="/contact?id=1"))
        self.assertEqual(self.post.call_args.args, ("http://ntfy/site",))
        sent = self.post.call_args.kwargs
        self.assertEqual(sent["data"], b"hi\nthere")
        self.assertEqual(sent["params"], {
            "title": "Message from 李雷",
            "click": "https://command.aghoghomena.com/contact?id=1",
            "actions": "[]",
        })
        self.assertEqual(sent["headers"], {"Authorization": "Bearer tk_made_up"})
        self.assertTrue(sent["timeout"])

    def test_a_missing_setting_turns_alerts_off(self):
        for name in SET:
            with self.subTest(name=name):
                self.assertFalse(self.send("t", "m", env={**SET, name: ""}))
                self.post.assert_not_called()

    def test_a_long_text_is_cut_by_size_not_letters(self):
        self.send("t", "é" * 5000)
        sent = self.post.call_args.kwargs["data"]
        self.assertLessEqual(len(sent), alerts.MAX_BYTES)
        text = sent.decode()
        self.assertTrue(text.endswith(alerts.CUT))
        self.assertNotIn("\ufffd", text)

    def test_a_failure_is_logged_without_the_message(self):
        for failure in (requests.ConnectionError("secret words"), requests.Timeout("secret words")):
            with mock.patch.dict("os.environ", SET), \
                    mock.patch("base.alerts.requests.post", side_effect=failure), \
                    self.assertLogs("base.alerts", "ERROR") as logs:
                self.assertFalse(alerts.send("t", "secret words"))
            self.assertNotIn("secret", "\n".join(logs.output))
