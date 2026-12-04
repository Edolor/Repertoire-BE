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
        self.client.post(reverse("contact:create"), self.data)
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[0].to, [self.data["email"]])

    def test_rejects_links_and_line_breaks_in_name(self):
        for name in ["Win money at http://spam.example", "visit spam.xyz now",
                     "John\nBuy now", "www.example.org"]:
            data = {**self.data, "name": name}
            response = self.client.post(reverse("contact:create"), data)
            self.assertEqual(response.status_code, 400, name)
        self.assertEqual(Contact.objects.count(), 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_accepts_ordinary_names(self):
        for name in ["Dr. Ana Ruiz", "Zoë O'Neil", "李雷"]:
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
