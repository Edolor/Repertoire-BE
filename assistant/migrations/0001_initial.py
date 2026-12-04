"""
Initial schema for the assistant app.

The first operation creates the pgvector extension. It is version
independent (raw SQL) so it works whether or not the pgvector Python
package ships a migration operation for the installed version. The
Postgres role used by the app must be allowed to CREATE EXTENSION; the
pgvector/pgvector image's default superuser is. IF NOT EXISTS makes it
idempotent and safe to re-run.
"""

import django.db.models.deletion
import django.utils.timezone
import uuid

from django.db import migrations, models
import pgvector.django

import assistant.models


class Migration(migrations.Migration):

    initial = True

    dependencies = []

    operations = [
        migrations.RunSQL(
            sql="CREATE EXTENSION IF NOT EXISTS vector",
            reverse_sql="DROP EXTENSION IF EXISTS vector",
        ),
        migrations.CreateModel(
            name="Conversation",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "visitor_id",
                    models.CharField(blank=True, db_index=True, max_length=128),
                ),
                ("flagged_count", models.IntegerField(default=0)),
                (
                    "created_at",
                    models.DateTimeField(default=django.utils.timezone.now),
                ),
            ],
        ),
        migrations.CreateModel(
            name="Document",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("source_url", models.URLField(max_length=500)),
                ("title", models.CharField(blank=True, max_length=300)),
                ("chunk", models.TextField()),
                (
                    "content_hash",
                    models.CharField(
                        db_index=True, max_length=64, unique=True
                    ),
                ),
                (
                    "is_embedded",
                    models.BooleanField(db_index=True, default=True),
                ),
                (
                    "embedding",
                    pgvector.django.VectorField(
                        blank=True,
                        dimensions=assistant.models.EMBED_DIM,
                        null=True,
                    ),
                ),
                (
                    "created_at",
                    models.DateTimeField(default=django.utils.timezone.now),
                ),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
        ),
        migrations.CreateModel(
            name="Message",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "role",
                    models.CharField(
                        choices=[("user", "user"), ("model", "model")],
                        max_length=8,
                    ),
                ),
                ("content", models.TextField(blank=True)),
                (
                    "blocked_reason",
                    models.CharField(blank=True, max_length=64),
                ),
                ("input_tokens", models.IntegerField(blank=True, null=True)),
                ("output_tokens", models.IntegerField(blank=True, null=True)),
                (
                    "created_at",
                    models.DateTimeField(default=django.utils.timezone.now),
                ),
                (
                    "conversation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="messages",
                        to="assistant.conversation",
                    ),
                ),
            ],
        ),
        migrations.AddIndex(
            model_name="message",
            index=models.Index(
                fields=["conversation", "created_at"],
                name="assistant_m_convers_idx",
            ),
        ),
        migrations.AddIndex(
            model_name="document",
            index=pgvector.django.HnswIndex(
                ef_construction=64,
                fields=["embedding"],
                m=16,
                name="assistant_doc_embed_hnsw",
                opclasses=["vector_cosine_ops"],
            ),
        ),
    ]
