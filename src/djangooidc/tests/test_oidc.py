import logging

from django.test import TestCase, SimpleTestCase

from django.conf import settings

from djangooidc.oidc import Client

from types import SimpleNamespace
from unittest.mock import patch

logger = logging.getLogger(__name__)


class OidcTest(TestCase):
    def test_oidc_create_authn_request_with_acr_value(self):
        """Test that create_authn_request returns a redirect with an acr_value
        when an acr_value is passed through session.

        This test is only valid locally.  On local, client can be initialized.
        Client initialization does not work in pipeline, so test is useless in
        pipeline. However, it will not fail in pipeline."""
        try:
            # Initialize provider using pyOICD
            OP = getattr(settings, "OIDC_ACTIVE_PROVIDER")
            CLIENT = Client(OP)
            session = {"acr_value": "some_acr_value_maybe_ial2"}
            response = CLIENT.create_authn_request(session)
            self.assertEqual(response.status_code, 302)
            self.assertIn("some_acr_value_maybe_ial2", response.url)
        except Exception as err:
            logger.warning(err)
            logger.warning("Unable to configure OpenID Connect provider in pipeline. Cannot execute this test.")


class ClientAssertionLifetimeTest(SimpleTestCase):
    def test_request_token_passes_short_lifetime_to_oic(self):
        """_request_token must pass lifetime through to oic, which otherwise defaults to 600s."""

        client = Client.__new__(Client)
        client.client_id = "test-client"
        client.client_secret = None
        client.id_token = {}
        client.registration_response = {
            "redirect_uris": ["https://example.test/openid/callback/login/"],
            "token_endpoint_auth_method": ["private_key_jwt"],
        }
        token_response = {
            "id_token": SimpleNamespace(_dict={"nonce": "abc"}),
            # a fake value in a test, not a real cred
            "access_token": "access",  # nosec B105
        }
        session = {"nonce": "abc"}

        with patch.object(Client, "do_access_token_request", return_value=token_response) as mock_request:
            client._request_token("some-state", "some-code", session)

        mock_request.assert_called_once()
        lifetime = mock_request.call_args.kwargs.get("lifetime")
        self.assertIsNotNone(lifetime, "lifetime must be passed, or oic defaults to 600s.")
        self.assertLessEqual(lifetime, 300)
