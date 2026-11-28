from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from oauth2_provider.models import AccessToken, Application

from .models import WorkspaceSyncState
from .views import WORKSPACES_CLIENT_ID


class WorkspaceSyncViewTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="workspace-user",
            email="workspace@example.com",
            password="test-password",
            has_completed_onboarding=True,
        )
        self.client.force_login(self.user)

    def test_sync_page_links_to_workspaces_authorization(self):
        with self.settings(VASTO_WORKSPACE_BASE_URL="http://127.0.0.1:8001"):
            response = self.client.get(reverse("workspace:sync"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "workspace/sync.html")
        self.assertContains(response, 'href="http://127.0.0.1:8001/api/auth/vasto/start/"')
        self.assertNotContains(response, "session_key")

    def test_sync_page_explains_when_workspace_is_not_configured(self):
        with self.settings(VASTO_WORKSPACE_BASE_URL=""):
            response = self.client.get(reverse("workspace:sync"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "workspace/sync.html")
        self.assertContains(response, "VASTO_WORKSPACE_BASE_URL")

    def test_sync_page_requires_authentication(self):
        self.client.logout()

        response = self.client.get(reverse("workspace:sync"))

        self.assertRedirects(
            response,
            f"{reverse('login_direct')}?next={reverse('workspace:sync')}",
        )

    def test_sync_page_rejects_post(self):
        response = self.client.post(reverse("workspace:sync"))

        self.assertEqual(response.status_code, 405)

    def test_dismissal_records_state_and_redirects_home(self):
        response = self.client.post(reverse("workspace:dismiss"))

        self.assertRedirects(response, reverse("posts:home"))
        state = WorkspaceSyncState.objects.get(user=self.user)
        self.assertIsNotNone(state.dismissed_at)

    def test_home_shows_notification_and_desktop_workspace_link(self):
        response = self.client.get(reverse("posts:home"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Sync your vasto account to vasto Workspace")
        self.assertContains(response, reverse("workspace:sync"))
        self.assertContains(response, "d-none d-lg-flex")

    def test_dismissed_user_no_longer_sees_home_notification(self):
        self.client.post(reverse("workspace:dismiss"))

        response = self.client.get(reverse("posts:home"))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Sync your vasto account to vasto Workspace")


class WorkspaceSyncApiTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="workspace-api-user",
            email="workspace-api@example.com",
            password="test-password",
            has_completed_onboarding=True,
        )
        self.client.force_login(self.user)

    def test_sync_status_requires_authentication(self):
        self.client.logout()
        response = self.client.get("/api/v1/workspace/sync/")
        self.assertEqual(response.status_code, 401)

    def test_sync_status_reports_configuration_and_state(self):
        with self.settings(
            VASTO_WORKSPACE_BASE_URL="http://127.0.0.1:8001",
            VASTO_WORKSPACE_APP_URL="http://127.0.0.1:3000",
        ):
            response = self.client.get("/api/v1/workspace/sync/")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["configured"])
        self.assertEqual(
            payload["authorization_url"],
            "http://127.0.0.1:8001/api/auth/vasto/start/",
        )
        self.assertFalse(payload["is_authorized"])
        self.assertEqual(payload["workspace_app_url"], "http://127.0.0.1:3000")
        self.assertEqual(payload["account"]["username"], "workspace-api-user")
        self.assertTrue(payload["notification"]["show"])
        self.assertNotIn("session_key", str(payload))

    def test_sync_status_unconfigured(self):
        with self.settings(VASTO_WORKSPACE_BASE_URL=""):
            response = self.client.get("/api/v1/workspace/sync/")
        payload = response.json()
        self.assertFalse(payload["configured"])
        self.assertIsNone(payload["authorization_url"])

    def test_dismiss_api_records_state(self):
        response = self.client.post("/api/v1/workspace/dismiss/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        state = WorkspaceSyncState.objects.get(user=self.user)
        self.assertIsNotNone(state.dismissed_at)

        status = self.client.get("/api/v1/workspace/sync/").json()
        self.assertFalse(status["notification"]["show"])

    def test_revoke_api_revokes_workspaces_tokens_only(self):
        app = Application.objects.create(
            name="Vasto Workspaces (Local)",
            client_id=WORKSPACES_CLIENT_ID,
            client_type=Application.CLIENT_CONFIDENTIAL,
            authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
            redirect_uris="http://127.0.0.1:8001/api/auth/vasto/callback/",
        )
        other = Application.objects.create(
            name="Other app",
            client_type=Application.CLIENT_CONFIDENTIAL,
            authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
            redirect_uris="http://example.com/cb/",
        )
        AccessToken.objects.create(
            user=self.user, application=app, token="ws-token",
            expires=timezone.now() + timedelta(hours=1),
            scope="openid profile email",
        )
        AccessToken.objects.create(
            user=self.user, application=other, token="other-token",
            expires=timezone.now() + timedelta(hours=1),
            scope="openid",
        )

        response = self.client.post("/api/v1/workspace/revoke/")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(AccessToken.objects.filter(application=app).exists())
        self.assertTrue(AccessToken.objects.filter(application=other).exists())

    def test_revoke_api_requires_post(self):
        response = self.client.get("/api/v1/workspace/revoke/")
        self.assertEqual(response.status_code, 405)


class WorkspaceAuthorizeContextTests(TestCase):
    REDIRECT_URI = "http://127.0.0.1:8001/api/auth/vasto/callback/"

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="consent-api-user",
            email="consent-api@example.com",
            password="test-password",
            has_completed_onboarding=True,
        )
        self.client.force_login(self.user)
        self.application = Application.objects.create(
            name="Vasto Workspaces Consent Test",
            client_type=Application.CLIENT_CONFIDENTIAL,
            authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
            redirect_uris=self.REDIRECT_URI,
            skip_authorization=False,
            algorithm=Application.RS256_ALGORITHM,
        )
        self.params = {
            "client_id": self.application.client_id,
            "redirect_uri": self.REDIRECT_URI,
            "response_type": "code",
            "scope": "openid profile email",
            "state": "state-123",
            "nonce": "nonce-456",
            "code_challenge": "A" * 43,
            "code_challenge_method": "S256",
        }

    def test_context_requires_authentication(self):
        self.client.logout()
        response = self.client.get(
            "/api/v1/workspace/authorize-context/", self.params
        )
        self.assertEqual(response.status_code, 401)

    def test_context_returns_consent_fields(self):
        response = self.client.get(
            "/api/v1/workspace/authorize-context/", self.params
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["state"], "consent")
        self.assertEqual(
            payload["application"]["name"], "Vasto Workspaces Consent Test"
        )
        self.assertIn("OpenID Connect identity", payload["scopes"])
        self.assertFalse(payload["is_already_authorized"])
        self.assertEqual(payload["form"]["client_id"], self.application.client_id)
        self.assertEqual(payload["form"]["state"], "state-123")
        self.assertEqual(payload["form"]["nonce"], "nonce-456")
        self.assertTrue(payload["csrf_token"])
        self.assertTrue(payload["authorize_url"].endswith("/o/authorize/"))
        self.assertNotIn("client_secret", str(payload))

    def test_context_rejects_invalid_request(self):
        bad = dict(self.params, redirect_uri="https://evil.example/cb")
        response = self.client.get(
            "/api/v1/workspace/authorize-context/", bad
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()["error"]["code"], "invalid_authorization_request"
        )


class WorkspaceAuthorizeRedirectTests(TestCase):
    REDIRECT_URI = "http://127.0.0.1:8001/api/auth/vasto/callback/"

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="redirect-user",
            email="redirect@example.com",
            password="test-password",
            has_completed_onboarding=True,
        )
        self.client.force_login(self.user)
        self.application = Application.objects.create(
            name="Vasto Workspaces Redirect Test",
            client_type=Application.CLIENT_CONFIDENTIAL,
            authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
            redirect_uris=self.REDIRECT_URI,
            skip_authorization=False,
            algorithm=Application.RS256_ALGORITHM,
        )
        self.params = {
            "client_id": self.application.client_id,
            "redirect_uri": self.REDIRECT_URI,
            "response_type": "code",
            "scope": "openid profile email",
            "state": "state-123",
            "code_challenge": "A" * 43,
            "code_challenge_method": "S256",
        }

    def test_consent_redirects_to_react_when_configured(self):
        with self.settings(VASTO_REACT_APP_URL="https://app-dev.pwaninet.app"):
            response = self.client.get("/o/authorize/", self.params)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            response["Location"].startswith(
                "https://app-dev.pwaninet.app/workspace/authorize?"
            )
        )
        self.assertIn("client_id=", response["Location"])
        self.assertIn("state=state-123", response["Location"])

    def test_consent_renders_django_template_without_react_url(self):
        with self.settings(VASTO_REACT_APP_URL=""):
            response = self.client.get("/o/authorize/", self.params)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "workspace/sync.html")

    def test_auto_approval_still_redirects_to_client(self):
        AccessToken.objects.create(
            user=self.user,
            application=self.application,
            token="existing-token",
            expires=timezone.now() + timedelta(hours=1),
            scope="openid profile email",
        )
        with self.settings(VASTO_REACT_APP_URL="https://app-dev.pwaninet.app"):
            response = self.client.get("/o/authorize/", self.params)
        # DOT auto-approval must keep redirecting to the client callback,
        # never to the React consent page.
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            response["Location"].startswith(self.REDIRECT_URI)
        )
