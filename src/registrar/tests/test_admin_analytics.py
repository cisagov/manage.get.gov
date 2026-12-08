import re

from django.test import TestCase
from django.urls import reverse

from registrar.models import User
from .common import create_superuser

CHART_JS_URL = "https://cdn.jsdelivr.net/npm/chart.js"


class TestAnalyticsPageWithoutChartJs(TestCase):
    """The analytics page shows growth data as tables; chart.js is no longer loaded anywhere in admin."""

    def setUp(self):
        super().setUp()
        self.superuser = create_superuser()
        self.client.force_login(self.superuser)

    def tearDown(self):
        super().tearDown()
        User.objects.all().delete()

    def test_analytics_page_renders_growth_tables(self):
        """All six growth tables render in place of the charts, and the date/export controls remain."""
        response = self.client.get(reverse("analytics"))
        self.assertEqual(response.status_code, 200)

        # JS hook used to wire up the date inputs and export/update buttons
        self.assertContains(response, 'class="analytics-growth-tables', count=1)
        for heading in [
            "Managed domains",
            "Unmanaged domains",
            "Deleted domains",
            "Ready domains",
            "Submitted requests",
            "All requests",
        ]:
            self.assertContains(response, f"<h3>{heading}</h3>", count=1)
        self.assertContains(response, 'class="usa-table usa-table--borderless"', count=6)
        self.assertContains(response, 'id="start"')
        self.assertContains(response, 'id="end"')
        self.assertContains(response, "exportLink", count=5)
        self.assertContains(response, "Update tables")

        # Each table header is a single, properly closed row (no stray empty header row)
        html = response.content.decode()
        growth_section = html[html.index('class="analytics-growth-tables') :]
        theads = re.findall(r"<thead>(.*?)</thead>", growth_section, flags=re.S)
        self.assertEqual(len(theads), 6)
        for thead in theads:
            self.assertEqual(thead.count("<tr"), 1)
            self.assertEqual(thead.count("</tr>"), 1)

        self.assertNotContains(response, "<canvas")
        self.assertNotContains(response, "analytics-dashboard-charts")
        self.assertNotContains(response, "Update charts")

    def test_admin_pages_do_not_load_chart_js(self):
        """chart.js is not loaded on admin pages or allowed by the CSP."""
        for url in [reverse("admin:index"), reverse("analytics")]:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, CHART_JS_URL)
                csp = response.headers.get("Content-Security-Policy", "")
                self.assertTrue(csp, "expected a Content-Security-Policy header")
                self.assertNotIn(CHART_JS_URL, csp)
