from importlib import reload

from django.http import Http404
from django.test import RequestFactory, TestCase, override_settings
from django.urls import NoReverseMatch, clear_url_caches, reverse

import registrar.config.urls as project_urls
from registrar.views.dev_playwright import playwright_purge, playwright_seed

import os
import subprocess
import sys


class TestPlaywrightSeedIsUnreachableInProduction(TestCase):
    def _reload_urls(self):
        clear_url_caches()
        reload(project_urls)

    def tearDown(self):
        # Restore the URLconf for the real settings after each override.
        self._reload_urls()

    @override_settings(IS_PRODUCTION=True, PLAYWRIGHT_SEED_ENABLED=False)
    def test_routes_not_registered_with_production_settings(self):
        self._reload_urls()
        for name in ("dev-playwright-seed", "dev-playwright-purge"):
            with self.assertRaises(NoReverseMatch):
                reverse(name)

    @override_settings(IS_PRODUCTION=True, PLAYWRIGHT_SEED_ENABLED=False)
    def test_views_404_with_production_settings(self):
        factory = RequestFactory()
        with self.assertRaises(Http404):
            playwright_seed(factory.get("/api/v1/dev/playwright-seed"))
        with self.assertRaises(Http404):
            playwright_purge(factory.post("/api/v1/dev/playwright-purge"))

    def test_production_disables_seed_even_when_opted_in(self):
        env = os.environ.copy()  # Existing test environment supplies required settings.
        env.update(
            {
                "DJANGO_SETTINGS_MODULE": "registrar.config.settings",
                "DJANGO_DEBUG": "True",
                "IS_PRODUCTION": "True",
                "DJANGO_BASE_URL": "http://localhost:8080",
                "PLAYWRIGHT_SEED_ENABLED": "True",
            }
        )

        subprocess.run(
            [
                sys.executable,
                "-c",
                "from django.conf import settings; "
                "assert settings.IS_PRODUCTION; "
                "assert not settings.PLAYWRIGHT_SEED_ENABLED",
            ],
            env=env,
            check=True,
        )
