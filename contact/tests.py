from unittest import mock

from django.core import mail
from django.core.cache import cache
from rest_framework.test import APITestCase
from rest_framework import status
from django.urls import reverse

from .models import Contact


class ContactTestCase(APITestCase):
    def setUp(self):
        cache.clear()
        self.data = {
            "name": "John doe",
            "email": "johm@gmail.com",
            "message": "I am enquiring about something"
        }

        self.invalid_data_0 = {
            "name": "",
            "email": "johm@gmail.com",
            "message": "I am enquiring about something"
        }

        self.invalid_data_1 = {
            "name": "John doe",
            "email": "johm",
            "message": "I am enquiring about something"
        }

        self.invalid_data_2 = {
            "name": "John doe",
            "email": "johm@gmail.com",
            "message": ""
        }

        self.invalid_data_3 = {
            "name": "John doe",
            "email": "",
            "message": "I am enquiring about something"
        }

    def test_create_contact(self):
        response = self.client.post(reverse("contact:create"), self.data)
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def test_create_contact_err(self):
        """
        Testing creation of contact message with incomplete data
        """
        response = self.client.post(
            reverse("contact:create"), self.invalid_data_0)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

        response = self.client.post(
            reverse("contact:create"), self.invalid_data_1)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

        response = self.client.post(
            reverse("contact:create"), self.invalid_data_2)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

        response = self.client.post(
            reverse("contact:create"), self.invalid_data_3)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_saves_visitor_ip_from_cloudflare(self):
        self.client.post(reverse("contact:create"), self.data,
                         HTTP_CF_CONNECTING_IP="203.0.113.7")
        self.assertEqual(Contact.objects.get().ip_address, "203.0.113.7")

    def test_sends_reply_and_notification(self):
        with mock.patch.dict("os.environ", {"PERSONAL_EMAIL": "owner@example.com"}):
            self.client.post(reverse("contact:create"), self.data)
        self.assertEqual(
            [m.to for m in mail.outbox], [[self.data["email"]], ["owner@example.com"]]
        )

    def test_rejects_links_and_line_breaks_in_name(self):
        for name in ["Win money at http://spam.example", "visit spam.xyz now",
                     "John\nBuy now", "www.example.org", "bit.ly/x", "evil.co",
                     "John\u2028Buy", "a@b", "spam.click/x", "x:y",
                     "evil.COM", "Evil.Com", "caf\u00e9.com", "\u4f8b\u5b50.com", "evil.com1",
                     "evil.\u0440\u0444", "evil\u200c.com", "\uff45\uff56\uff49\uff4c.\uff43\uff4f\uff4d",
                     "1.2.3.4", "St.John Smith"]:
            cache.clear()  # every attempt counts toward the daily limit
            data = {**self.data, "name": name}
            response = self.client.post(reverse("contact:create"), data)
            self.assertEqual(response.status_code, 400, name)
        self.assertEqual(Contact.objects.count(), 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_accepts_ordinary_names(self):
        for name in ["Dr. Ana Ruiz", "Zoë O'Neil", "李雷", "Jean-Luc Picard", "J. R. R. Tolkien", "Nguyễn Văn A",
                     "St. John Smith", "Ph.D Smith", "J.R.R. Tolkien", "Ernst & Young", "Jane Doe (Acme)", "Smith 3rd",
                     "Ana\u00a0Ruiz", "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645"]:
            cache.clear()
            response = self.client.post(reverse("contact:create"), {**self.data, "name": name})
            self.assertEqual(response.status_code, 201, name)

    def test_rejects_oversized_message(self):
        data = {**self.data, "message": "x" * 5001}
        response = self.client.post(reverse("contact:create"), data)
        self.assertEqual(response.status_code, 400)

    def test_limit_is_per_visitor_not_per_proxy(self):
        url = reverse("contact:create")
        for _ in range(10):
            self.assertEqual(self.client.post(url, self.data, HTTP_CF_CONNECTING_IP="198.51.100.1").status_code, 201)
        self.assertEqual(self.client.post(url, self.data, HTTP_CF_CONNECTING_IP="198.51.100.1").status_code, 429)
        # A different visitor behind the same proxy is still let through.
        self.assertEqual(self.client.post(url, self.data, HTTP_CF_CONNECTING_IP="198.51.100.2").status_code, 201)

    def test_forged_forwarded_for_does_not_reset_the_limit(self):
        url = reverse("contact:create")
        for i in range(11):
            response = self.client.post(url, self.data, HTTP_CF_CONNECTING_IP="198.51.100.9",
                                        HTTP_X_FORWARDED_FOR=f"10.0.0.{i}")
        self.assertEqual(response.status_code, 429)

    def test_spoofed_or_garbage_ip_is_not_stored(self):
        self.client.post(reverse("contact:create"), self.data,
                         HTTP_CF_CONNECTING_IP="<script>", HTTP_X_REAL_IP="1.2.3.4")
        self.assertEqual(Contact.objects.get().ip_address, "127.0.0.1")

    def test_refused_reply_still_notifies_owner(self):
        from contact import mail as contact_mail
        with mock.patch.object(contact_mail, "send_mail", side_effect=[Exception("refused"), 1]) as send:
            with self.assertLogs("contact.signals", level="ERROR"):
                response = self.client.post(reverse("contact:create"), self.data)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(send.call_count, 2)

    def test_restoring_a_backup_sends_no_mail(self):
        import json, tempfile, os
        from django.core.management import call_command
        fixture = [{"model": "contact.contact", "pk": "6f1c1d5e-7a52-4c5a-9a55-2c1b0b8f0c11",
                    "fields": {"name": "Old Sender", "email": "old@example.com", "message": "hi",
                               "created": "2025-01-01T00:00:00Z", "ip_address": None}}]
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(fixture, f)
        try:
            call_command("loaddata", f.name, verbosity=0)
        finally:
            os.unlink(f.name)
        self.assertEqual(Contact.objects.count(), 1)
        self.assertEqual(len(mail.outbox), 0)
