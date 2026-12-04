"""
Verification helper. Lists the provider's live model catalogue and
confirms the configured chat/classifier/embed ids exist and that the
embedding model's output width matches the pgvector column (EMBED_DIM).
A width mismatch is a silent correctness bug, so this fails loudly.
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from assistant.llm import get_llm_client
from assistant.models import EMBED_DIM


class Command(BaseCommand):
    help = "List live models and validate configured ids + embedding dim."

    def handle(self, *args, **opts):
        client = get_llm_client()
        models = client.list_models()
        self.stdout.write(f"provider exposes {len(models)} model(s):")
        for m in models:
            self.stdout.write(f"  {m}")

        configured = {
            "chat": settings.ASSISTANT_MODEL_CHAT,
            "classifier": settings.ASSISTANT_MODEL_CLASSIFIER,
            "embed": settings.ASSISTANT_MODEL_EMBED,
        }
        self.stdout.write(f"configured: {configured}")

        joined = " ".join(models)
        for label, mid in configured.items():
            present = mid in joined
            flag = self.style.SUCCESS("ok") if present else self.style.WARNING(
                "NOT LISTED"
            )
            self.stdout.write(f"  {label}={mid}: {flag}")

        vec = client.embed("dimension probe").vector
        self.stdout.write(
            f"embedding width: live={len(vec)} column(EMBED_DIM)={EMBED_DIM}"
        )
        if len(vec) != EMBED_DIM:
            raise CommandError(
                f"Embedding width {len(vec)} != column {EMBED_DIM}. "
                f"Change EMBED_DIM in assistant/models.py and regenerate the "
                f"migration, or pick a {EMBED_DIM}-d embedding model."
            )
        self.stdout.write(self.style.SUCCESS("embedding dimension OK"))
