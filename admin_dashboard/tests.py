import json

from django.test import TestCase, Client
from django.contrib.auth import get_user_model
from django.urls import reverse
from courses.models import Course, Year

User = get_user_model()


class DjangoAdminLinkTests(TestCase):
    """Test cases for Django Admin links inside vasto UI"""

    def setUp(self):
        self.course = Course.objects.create(name='Computer Science')
        self.year = Year.objects.create(course=self.course, level=1)

        self.staff_user = User.objects.create_user(
            username='staffadmin',
            email='staff@example.com',
            course=self.course,
            year=self.year,
            password='Password123!',
            is_staff=True,
            is_superuser=True,
            has_completed_onboarding=True,
        )

        self.regular_user = User.objects.create_user(
            username='regularstudent',
            email='student@example.com',
            course=self.course,
            year=self.year,
            password='Password123!',
            is_staff=False,
            has_completed_onboarding=True,
        )

        self.staff_client = Client()
        self.staff_client.force_login(self.staff_user)

        self.regular_client = Client()
        self.regular_client.force_login(self.regular_user)

    def test_settings_page_has_django_admin_for_staff(self):
        """Staff users should see Django Admin link in settings"""
        response = self.staff_client.get(reverse('users:settings'))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn('/admin/', content)
        self.assertIn('Django Admin', content)
        self.assertIn('data-bypass-htmx="true"', content)

    def test_settings_page_hides_django_admin_for_regular_user(self):
        """Regular users should not see Django Admin link in settings"""
        response = self.regular_client.get(reverse('users:settings'))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertNotIn('Django Admin', content)

    def test_profile_page_has_django_admin_for_staff(self):
        """Staff user viewing own profile should see DJANGO ADMIN button"""
        response = self.staff_client.get(reverse('users:profile', args=[self.staff_user.username]))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn('DJANGO ADMIN', content)
        self.assertIn('/admin/', content)
        self.assertIn('data-bypass-htmx="true"', content)

    def test_profile_page_hides_django_admin_for_regular_user(self):
        """Regular user viewing own profile should not see DJANGO ADMIN button"""
        response = self.regular_client.get(reverse('users:profile', args=[self.regular_user.username]))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertNotIn('DJANGO ADMIN', content)

    def test_admin_dashboard_has_django_admin_button(self):
        """Admin dashboard should have a Django Admin button in header"""
        response = self.staff_client.get(reverse('admin_dashboard:dashboard_home'))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn('Django Admin', content)
        self.assertIn('/admin/', content)
        self.assertIn('data-bypass-htmx="true"', content)

    def test_top_nav_and_left_rail_have_django_admin_for_staff(self):
        """Top navigation and desktop left rail should contain Django Admin links for staff"""
        response = self.staff_client.get(reverse('posts:home'))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn('/admin/', content)
        self.assertIn('Django Admin', content)

    def test_django_admin_base_template_has_return_to_vasto_link(self):
        """Django admin site should render vasto branding and Return to vasto link"""
        response = self.staff_client.get(reverse('admin:index'))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn('VASTO', content)
        self.assertIn('Return to vasto App', content)
        self.assertIn('Admin Dashboard', content)


class CommandCenterRouteTests(TestCase):
    """The command-center routes: staff reach them, nobody else does.

    Every new route repeats ``@login_required`` + ``@user_passes_test(is_admin)``
    (no middleware gate), so each route needs its own guard coverage.
    """

    def setUp(self):
        self.course = Course.objects.create(name='Computer Science')
        self.year = Year.objects.create(course=self.course, level=1)

        self.staff_user = User.objects.create_user(
            username='commandstaff',
            email='command@example.com',
            course=self.course,
            year=self.year,
            password='Password123!',
            is_staff=True,
            has_completed_onboarding=True,
        )
        self.regular_user = User.objects.create_user(
            username='commandstudent',
            email='command.student@example.com',
            course=self.course,
            year=self.year,
            password='Password123!',
            is_staff=False,
            has_completed_onboarding=True,
        )

        self.staff_client = Client()
        self.staff_client.force_login(self.staff_user)
        self.regular_client = Client()
        self.regular_client.force_login(self.regular_user)
        self.anon_client = Client()

    # -- staff reach every page, wrapped in the workspace shell -------------
    def test_staff_can_open_all_new_pages(self):
        for name in ('dashboard_home',):
            with self.subTest(route=name):
                response = self.staff_client.get(reverse(f'admin_dashboard:{name}'))
                self.assertEqual(response.status_code, 200)
                content = response.content.decode()
                self.assertIn('admin-workspace', content)
                self.assertIn('adw-active', content)

    def test_new_pages_render_hx_navigation_partial(self):
        response = self.staff_client.get(
            reverse('admin_dashboard:dashboard_home'), HTTP_HX_REQUEST='true'
        )
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        # OOB rails + marker, no full page chrome
        self.assertIn('id="left-nav-rail"', content)
        self.assertIn('id="context-rail-target"', content)
        self.assertIn('id="admin-workspace"', content)
        self.assertIn('hx-swap-oob="true"', content)

    # -- non-staff are redirected per route --------------------------------
    def test_regular_user_is_redirected_on_every_new_route(self):
        for name in ('dashboard_home',):
            with self.subTest(route=name):
                response = self.regular_client.get(reverse(f'admin_dashboard:{name}'))
                self.assertEqual(response.status_code, 302)
                self.assertIn('login', response['Location'])

    def test_anonymous_user_is_redirected_on_every_new_route(self):
        for name in ('dashboard_home',):
            with self.subTest(route=name):
                response = self.anon_client.get(reverse(f'admin_dashboard:{name}'))
                self.assertEqual(response.status_code, 302)
                self.assertIn('login', response['Location'])

    def test_retired_ai_console_routes_return_404(self):
        """Legacy Pwanimate AI admin was retired for the Spark Engine admin."""
        for path in ('/dashboard/ai/providers/', '/dashboard/ai/models/',
                     '/dashboard/ai/models/toggle/', '/dashboard/ai/usage/'):
            with self.subTest(path=path):
                response = self.staff_client.get(path)
                self.assertEqual(response.status_code, 404)

    def test_staff_can_reach_user_logins_and_admin_manager(self):
        for name in ('user_logins', 'admin_manager'):
            with self.subTest(route=name):
                response = self.staff_client.get(reverse(f'admin_dashboard:{name}'))
                self.assertEqual(response.status_code, 200)
                self.assertIn('admin-workspace', response.content.decode())

    def test_regular_user_is_redirected_on_user_logins_and_admin_manager(self):
        for name in ('user_logins', 'admin_manager'):
            with self.subTest(route=name):
                response = self.regular_client.get(reverse(f'admin_dashboard:{name}'))
                self.assertEqual(response.status_code, 302)
                self.assertIn('login', response['Location'])

    def test_anonymous_user_is_redirected_on_user_logins_and_admin_manager(self):
        for name in ('user_logins', 'admin_manager'):
            with self.subTest(route=name):
                response = self.anon_client.get(reverse(f'admin_dashboard:{name}'))
                self.assertEqual(response.status_code, 302)
                self.assertIn('login', response['Location'])

    def test_non_superuser_cannot_revoke_admin_sessions(self):
        self.course  # silence linters about unused setUp state
        target = User.objects.create_user(
            username='targetadmin',
            email='target@example.com',
            course=self.course,
            year=self.year,
            password='Password123!',
            is_staff=True,
            has_completed_onboarding=True,
        )
        response = self.staff_client.post(
            reverse('admin_dashboard:revoke_user_sessions', args=[target.id]),
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn('login', response['Location'])

    def test_superuser_revoke_removes_sessions_and_redirects(self):
        from users.models import UserSession

        superuser = User.objects.create_user(
            username='commandsuper',
            email='command.super@example.com',
            course=self.course,
            year=self.year,
            password='Password123!',
            is_staff=True,
            is_superuser=True,
            has_completed_onboarding=True,
        )
        super_client = Client()
        super_client.force_login(superuser)

        target = User.objects.create_user(
            username='revoke_target',
            email='revoke@example.com',
            course=self.course,
            year=self.year,
            password='Password123!',
            is_staff=True,
            has_completed_onboarding=True,
        )
        UserSession.objects.create(
            user=target,
            session_key='revoke-session-key-0001',
            ip_address='127.0.0.1',
            user_agent='UnitTestAgent/1.0',
            device_name='UnitTestDevice',
            device_type='desktop',
            browser='TestBrowser',
            operating_system='TestOS',
            location='Test City',
            is_current=True,
        )

        resp = super_client.post(
            reverse('admin_dashboard:revoke_user_sessions', args=[target.id]),
        )
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(UserSession.objects.filter(user=target).exists())


class AdminJsonApiTests(TestCase):
    """VADM-01: /api/v1/admin/* JSON contracts for the React workspace.

    Same guards as the HTML views, expressed as JSON: anonymous → 401,
    authenticated non-staff → 403, staff → 200, superuser-only revoke.
    """

    def setUp(self):
        from courses.models import Course, Year
        self.course = Course.objects.create(name='Computer Science')
        self.year = Year.objects.create(course=self.course, level=1)
        self.staff_user = User.objects.create_user(
            username='apiadmin', email='apiadmin@example.com',
            course=self.course, year=self.year, password='Password123!',
            is_staff=True, has_completed_onboarding=True,
        )
        self.superuser = User.objects.create_user(
            username='apisu', email='apisu@example.com',
            course=self.course, year=self.year, password='Password123!',
            is_staff=True, is_superuser=True, has_completed_onboarding=True,
        )
        self.regular_user = User.objects.create_user(
            username='apistudent', email='apistudent@example.com',
            course=self.course, year=self.year, password='Password123!',
            is_staff=False, has_completed_onboarding=True,
        )
        self.staff_client = Client()
        self.staff_client.force_login(self.staff_user)
        self.super_client = Client()
        self.super_client.force_login(self.superuser)
        self.regular_client = Client()
        self.regular_client.force_login(self.regular_user)
        self.anon_client = Client()

    def _get(self, client, path, **kw):
        return client.get(f'/api/v1/admin/{path}', **kw)

    def _post(self, client, path, data=None, **kw):
        return client.post(
            f'/api/v1/admin/{path}',
            data=json.dumps(data or {}),
            content_type='application/json',
            **kw,
        )

    # -- gates ---------------------------------------------------------------
    def test_anonymous_gets_401_on_workspace_endpoints(self):
        for path in ('workspace/', 'overview/', 'documents/', 'logins/', 'admins/', 'feedback/'):
            with self.subTest(path=path):
                response = self._get(self.anon_client, path)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json()['error']['code'], 'authentication_required')

    def test_non_staff_gets_403(self):
        for path in ('workspace/', 'overview/', 'documents/', 'logins/', 'admins/', 'feedback/'):
            with self.subTest(path=path):
                response = self._get(self.regular_client, path)
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.json()['error']['code'], 'permission_denied')

    def test_staff_gets_workspace_context(self):
        response = self._get(self.staff_client, 'workspace/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        for key in ('ops', 'engines', 'providers', 'registry', 'viewer'):
            self.assertIn(key, data)
        self.assertEqual(data['viewer']['username'], 'apiadmin')
        self.assertFalse(data['viewer']['is_superuser'])

    def test_overview_payload_matches_service_shape(self):
        response = self._get(self.staff_client, 'overview/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        for key in ('total_users', 'online_users', 'daily_active_users',
                    'pending_reports', 'unread_feedback_count',
                    'open_tickets_count', 'recent_feedback',
                    'chart_labels', 'growth_data', 'active_data'):
            self.assertIn(key, data)
        self.assertEqual(len(data['chart_labels']), 14)
        self.assertEqual(len(data['growth_data']), 14)

    def test_documents_endpoint_filters_and_paginates(self):
        response = self._get(self.staff_client, 'documents/',
                             data={'tab': 'all', 'q': ''})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        for key in ('summary', 'tabs', 'rows', 'page', 'status_choices',
                    'visibility_choices', 'sort_options'):
            self.assertIn(key, data)

    # -- session revocation ----------------------------------------------------
    def test_non_superuser_cannot_revoke(self):
        response = self._post(self.staff_client, f'admins/{self.superuser.pk}/revoke-sessions/')
        self.assertEqual(response.status_code, 403)

    def test_superuser_cannot_revoke_self(self):
        response = self._post(self.super_client, f'admins/{self.superuser.pk}/revoke-sessions/')
        self.assertEqual(response.status_code, 409)

    def test_superuser_revokes_staff_sessions(self):
        from users.models import UserSession
        UserSession.objects.create(
            user=self.staff_user, session_key='api-revoke-key-1',
            ip_address='127.0.0.1', user_agent='ApiTest/1.0',
            device_name='ApiDevice', device_type='desktop',
            browser='TestBrowser', operating_system='TestOS',
            location='Test City', is_current=True,
        )
        response = self._post(self.super_client, f'admins/{self.staff_user.pk}/revoke-sessions/')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(UserSession.objects.filter(user=self.staff_user).exists())

    def test_revoke_non_staff_target_404(self):
        response = self._post(self.super_client, f'admins/{self.regular_user.pk}/revoke-sessions/')
        self.assertEqual(response.status_code, 404)

    # -- feedback lifecycle ----------------------------------------------------
    def _make_ticket(self, sender=None):
        from admin_dashboard.models import FeedbackTicket
        return FeedbackTicket.objects.create(
            sender=sender or self.regular_user,
            subject='API test ticket',
            category='BUG',
            message='Something broke.',
        )

    def test_feedback_inbox_and_detail(self):
        ticket = self._make_ticket()
        response = self._get(self.staff_client, 'feedback/')
        self.assertEqual(response.status_code, 200)
        ids = [t['id'] for t in response.json()['tickets']]
        self.assertIn(str(ticket.id), ids)

        response = self._get(self.staff_client, f'feedback/{ticket.id}/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['ticket']['subject'], 'API test ticket')
        self.assertEqual(data['ticket']['status'], 'OPEN')  # UNREAD -> OPEN on view
        self.assertTrue(data['can_reply'])

    def test_admin_reply_sets_in_progress_and_replies(self):
        ticket = self._make_ticket()
        response = self._post(self.staff_client, f'feedback/{ticket.id}/reply/',
                              {'message': 'Looking into it.'})
        self.assertEqual(response.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, 'IN_PROGRESS')
        self.assertEqual(ticket.replies.count(), 1)

    def test_admin_reply_requires_message(self):
        ticket = self._make_ticket()
        response = self._post(self.staff_client, f'feedback/{ticket.id}/reply/', {'message': '  '})
        self.assertEqual(response.status_code, 400)

    def test_user_ticket_is_owner_scoped(self):
        ticket = self._make_ticket(sender=self.regular_user)
        # owner can read
        response = self._get(self.regular_client, f'feedback/user/{ticket.id}/')
        self.assertEqual(response.status_code, 200)
        # another user cannot (404, not 403 — mirrors get_object_or_404 sender=)
        other = User.objects.create_user(
            username='other', email='other@example.com',
            course=self.course, year=self.year, password='Password123!',
        )
        other_client = Client()
        other_client.force_login(other)
        response = self._get(other_client, f'feedback/user/{ticket.id}/')
        self.assertEqual(response.status_code, 404)
        # staff cannot read via the owner route either (sender mismatch)
        response = self._get(self.staff_client, f'feedback/user/{ticket.id}/')
        self.assertEqual(response.status_code, 404)

    def test_user_reply_reopens_ticket(self):
        ticket = self._make_ticket(sender=self.regular_user)
        ticket.status = 'IN_PROGRESS'
        ticket.save()
        response = self._post(self.regular_client, f'feedback/user/{ticket.id}/reply/',
                              {'message': 'Any update?'})
        self.assertEqual(response.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, 'OPEN')
        self.assertEqual(ticket.replies.count(), 1)

    def test_anonymous_cannot_use_user_ticket_routes(self):
        ticket = self._make_ticket()
        self.assertEqual(self._get(self.anon_client, f'feedback/user/{ticket.id}/').status_code, 401)
        self.assertEqual(
            self._post(self.anon_client, f'feedback/user/{ticket.id}/reply/', {'message': 'x'}).status_code,
            401,
        )

