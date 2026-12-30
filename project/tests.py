from django.urls import reverse
from . import models
from rest_framework.test import APITestCase
from rest_framework import status
from datetime import date
from unittest import mock

from gdstorage.storage import GoogleDriveStorage

from base.testing import FakeDrive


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


class DriveLinkTestCase(APITestCase):
    def setUp(self):
        self.drive = FakeDrive().install(self, models.gd_storage)
        self.projects = [
            models.Project.objects.create(
                title=f"Project {i}", description="D", created=date(2024, 1, i + 1),
                thumbnail=f"thumb{i}.png", domain="wb")
            for i in range(3)
        ]
        self.image = models.Image.objects.create(project=self.projects[0], url="shot.png")

    def get(self, name, **kwargs):
        response = self.client.get(reverse(name, kwargs=kwargs or None))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return response.json()

    def test_list_asks_drive_once_per_thumbnail(self):
        first = self.get("project:list")
        self.assertEqual(
            [p["thumbnail"] for p in first["results"]],
            [f"https://drive.test/thumb{i}.png?v=1" for i in (2, 1, 0)])
        self.assertEqual(len(self.drive.searches), 3)
        self.drive.searches.clear()
        self.assertEqual(self.get("project:list"), first)
        self.assertEqual(self.drive.searches, [])

    def test_detail_reuses_the_links_the_list_found(self):
        self.get("project:list")
        self.drive.searches.clear()
        body = self.get("project:detail", pk=self.projects[0].pk)
        self.assertEqual(body["thumbnail"], "https://drive.test/thumb0.png?v=1")
        self.assertEqual(body["images"], ["https://drive.test/shot.png?v=1"])
        self.assertEqual(
            [p["thumbnail"] for p in body["other_projects"]],
            ["https://drive.test/thumb2.png?v=1", "https://drive.test/thumb1.png?v=1"])
        self.assertEqual(self.drive.searches, ["name = 'shot.png'"])

    def test_saving_a_project_or_image_refreshes_its_link(self):
        self.get("project:detail", pk=self.projects[0].pk)
        self.drive.version = 2
        self.projects[0].save()
        self.image.save()
        body = self.get("project:detail", pk=self.projects[0].pk)
        self.assertEqual(body["thumbnail"], "https://drive.test/thumb0.png?v=2")
        self.assertEqual(body["images"], ["https://drive.test/shot.png?v=2"])
