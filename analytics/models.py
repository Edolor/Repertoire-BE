from django.db import models
from django.utils import timezone


class Click(models.Model):
    """One click on a page of the public site, for the console's heatmap.

    Anonymous by design: no IP, no visitor id, no element text. x is stored
    as the distance from the middle of the window, because the site's
    content is centred: a click on the same button lands on the same dx at
    any window width. y is measured from the top of the page.
    """

    MOBILE = "mobile"
    DESKTOP = "desktop"
    DEVICES = ((MOBILE, "mobile"), (DESKTOP, "desktop"))

    path = models.CharField(max_length=300)
    device = models.CharField(max_length=7, choices=DEVICES)
    dx = models.IntegerField()
    y = models.IntegerField()
    # What was clicked: a tag name such as "a" or "button", nothing more.
    target = models.CharField(max_length=16, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        indexes = [
            models.Index(fields=["path", "device", "created_at"], name="analytics_click_page_idx"),
        ]

    def __str__(self):
        return f"{self.path} {self.device} ({self.dx}, {self.y})"
