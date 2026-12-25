"""Render the real DNS records template for the local browser regression test."""

import json
import os
from pathlib import Path
from types import SimpleNamespace

import django
from django.contrib.staticfiles import finders
from django.core.management.utils import get_random_secret_key
from django.template.loader import render_to_string
from django.test import RequestFactory, override_settings


def main():
    os.environ.update(
        DJANGO_SETTINGS_MODULE="registrar.config.settings",
        DATABASE_URL="sqlite:///:memory:",
        DJANGO_BASE_URL="http://localhost",
        DJANGO_SECRET_KEY=get_random_secret_key(),
        REGISTRY_CL_ID="synthetic",
        REGISTRY_PASSWORD=get_random_secret_key(),
        REGISTRY_HOSTNAME="127.0.0.1",
        DNS_MOCK_EXTERNAL_APIS="True",
        AWS_EC2_METADATA_DISABLED="true",
        VCAP_SERVICES="{}",
    )
    django.setup()

    from django.contrib.auth.models import AnonymousUser
    from registrar.forms.domain import DomainDNSRecordForm

    domain = SimpleNamespace(pk=1, id=1, name="example.test", domain_info=True)
    request = RequestFactory().get("/domain/1/dns/records/", HTTP_HOST="localhost")
    request.user = AnonymousUser()
    request.session = {}
    with override_settings(ALLOWED_HOSTS=["localhost"]):
        html = render_to_string(
            "domain_dns_records.html",
            {"domain": domain, "form": DomainDNSRecordForm(domain_name=domain.name)},
            request=request,
        )

    htmx_path = Path(finders.find("django_htmx/htmx-2.js"))
    print(json.dumps({"html": html, "htmx": htmx_path.read_text()}))


if __name__ == "__main__":
    main()
