from django.urls import reverse
from . import models
from rest_framework.test import APITestCase
from rest_framework import status
from datetime import date
from unittest import mock

from gdstorage.storage import GoogleDriveStorage


# Files live on Google Drive in production. Tests never call Drive.
@mock.patch.object(GoogleDriveStorage, "url", lambda self, name: f"https://files.test/{name}")
class ProjectTestCase(APITestCase):
    """
    Test cases for project app
    """

    def setUp(self):
        self.project = models.Project.objects.create(title="Zender",
                                                     description="A file transfer application",
                                                     created=date.today(),
                                                     thumbnail="sample-file.png",
                                                     domain="ds",
                                                     )

    def test_project_list(self):
        response = self.client.get(reverse("project:list"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(models.Project.objects.all().count(), 1)
        self.assertEqual(models.Project.objects.get().title, "Zender")

    def test_project_detail(self):
        response = self.client.get(
            reverse("project:detail", args=(self.project.id,)))
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_project_create(self):
        data = {
            "title": "Zender - Updated",
            "description": "A file transfer application",
            "created": date.today(),
            "title": "Zender - Updated",
            "domain": "ds",
            "thumbnail": "wrong.png",
        }

        response = self.client.put(reverse("project:list"), data)
        self.assertEqual(response.status_code,
                         status.HTTP_405_METHOD_NOT_ALLOWED)

    def test_project_delete(self):
        response = self.client.delete(
            reverse("project:detail", args=(self.project.id,)))
        self.assertEqual(response.status_code,
                         status.HTTP_405_METHOD_NOT_ALLOWED)

    def test_project_update(self):
        data = {
            "title": "Zender - Updated",
            "description": "A file transfer application",
            "created": date.today(),
            "title": "Zender - Updated",
            "domain": "ds",
        }

        response = self.client.put(
            reverse("project:detail", args=(self.project.id,)), data)
        self.assertEqual(response.status_code,
                         status.HTTP_405_METHOD_NOT_ALLOWED)

        response = self.client.patch(
            reverse("project:detail", args=(self.project.id,)), data)
        self.assertEqual(response.status_code,
                         status.HTTP_405_METHOD_NOT_ALLOWED)

    def test_create_and_update_accept_django_save_arguments(self):
        self.project.title = "Zender 2"
        self.project.save(update_fields=["title"])
        self.project.refresh_from_db()
        self.assertEqual(self.project.title, "Zender 2")

    def test_tag_filter_lists_each_project_once(self):
        a = models.Tag.objects.create(name="web")
        b = models.Tag.objects.create(name="web")
        a.project.add(self.project)
        b.project.add(self.project)
        response = self.client.get(reverse("project:list"), {"tag": "web"})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.json()["count"], 1)
