#!/usr/bin/env python3
"""Tests hors-ligne du nettoyage. Lancer : python -m unittest -v"""

import unittest

import nettoyage_discord as net


class TestParse(unittest.TestCase):
    def test_lien_discord(self):
        link = "https://discord.com/channels/111111111111111111/222222222222222222/333333333333333333"
        self.assertEqual(net.parse_message_id(link), "333333333333333333")

    def test_id_brut_et_invalide(self):
        self.assertEqual(net.parse_message_id("333333333333333333"), "333333333333333333")
        self.assertIsNone(net.parse_message_id("pas un lien"))
        self.assertIsNone(net.parse_message_id("123"))

    def test_webhook_id_depuis_url(self):
        url = "https://discord.com/api/webhooks/1582486603660787712/abc..."
        self.assertEqual(net.webhook_id_from_url(url), "1582486603660787712")
        self.assertIsNone(net.webhook_id_from_url("https://example.com"))


class TestFiltre(unittest.TestCase):
    def test_garde_uniquement_notre_webhook(self):
        messages = [
            {"id": "1", "webhook_id": "999"},
            {"id": "2", "webhook_id": "111"},
            {"id": "3"},  # message humain
            {"id": "4", "webhook_id": "999"},
        ]
        own = net.filter_own_messages(messages, "999", limit=100)
        self.assertEqual([m["id"] for m in own], ["1", "4"])

    def test_limite(self):
        messages = [{"id": str(i), "webhook_id": "999"} for i in range(10)]
        self.assertEqual(len(net.filter_own_messages(messages, "999", limit=3)), 3)


if __name__ == "__main__":
    unittest.main()
