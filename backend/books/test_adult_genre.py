"""既有分類清單補上 18禁；空庫不先種，避免擋住 bootstrap。"""
import importlib
from types import SimpleNamespace

from django.apps import apps as django_apps
from django.db import connection
from django.test import TestCase

from books.models import Genre

MIGRATION = importlib.import_module("books.migrations.0036_adult_genre")


class AdultGenreMigrationTests(TestCase):
    def test_empty_table_is_left_for_bootstrap(self):
        Genre.objects.all().delete()
        MIGRATION.add_adult_genre(django_apps, SimpleNamespace(connection=connection))
        self.assertFalse(Genre.objects.exists())

    def test_existing_catalog_gets_the_restricted_adult_genre(self):
        Genre.objects.create(name="奇幻", sort_order=1)
        MIGRATION.add_adult_genre(django_apps, SimpleNamespace(connection=connection))
        genre = Genre.objects.get(name="18禁")
        self.assertTrue(genre.is_age_restricted)
        MIGRATION.add_adult_genre(django_apps, SimpleNamespace(connection=connection))
        self.assertEqual(Genre.objects.filter(name="18禁").count(), 1)

    def test_spaced_adult_genre_name_is_treated_as_already_present(self):
        Genre.objects.create(name="18 禁", sort_order=1)
        MIGRATION.add_adult_genre(django_apps, SimpleNamespace(connection=connection))
        self.assertEqual(Genre.objects.count(), 1)
