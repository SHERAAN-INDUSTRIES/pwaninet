import io
import tempfile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.files.storage import FileSystemStorage
from django.core.cache import cache
from django.test import Client, TestCase
from django.urls import reverse
from PIL import Image

from users.models import HeroShowcaseSet

User = get_user_model()


def _png_bytes():
    buffer = io.BytesIO()
    Image.new('RGB', (2, 2), (200, 30, 30)).save(buffer, format='PNG')
    return buffer.getvalue()


def _upload(name):
    return SimpleUploadedFile(name, _png_bytes(), content_type='image/png')


HERO_FIELDS = ('center_reel', 'pwani_gate', 'pwanimate', 'doc_repo')


class HeroShowcaseTestCase(TestCase):
    """Shared temp-storage setup so tests never touch the R2 bucket."""

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.storage = FileSystemStorage(location=self.tempdir.name)
        self.fields = [HeroShowcaseSet._meta.get_field(name) for name in HERO_FIELDS]
        self.original_storages = [field.storage for field in self.fields]
        for field in self.fields:
            field.storage = self.storage
        self.addCleanup(self._restore_storages)
        self.addCleanup(self.tempdir.cleanup)
        cache.clear()

    def _restore_storages(self):
        for field, storage in zip(self.fields, self.original_storages):
            field.storage = storage

    def make_set(self, name, active=True):
        return HeroShowcaseSet.objects.create(
            name=name,
            is_active=active,
            center_reel=_upload(f'{name}-reel.png'),
            pwani_gate=_upload(f'{name}-gate.png'),
            pwanimate=_upload(f'{name}-ai.png'),
            doc_repo=_upload(f'{name}-docs.png'),
        )


class HeroShowcaseAdminTests(HeroShowcaseTestCase):
    def setUp(self):
        super().setUp()
        # Tests create their own fixtures; clear leftovers from prior tests
        # in this shared test database so activation assertions are exact.
        HeroShowcaseSet.objects.all().delete()
        self.admin = User.objects.create_superuser(
            'hero-admin', 'hero-admin@example.test', 'test-pass-123'
        )
        self.client.force_login(self.admin)

    def test_changelist_returns_200_with_previews_and_active_badge(self):
        showcase = self.make_set('Set A')
        response = self.client.get(reverse('admin:users_heroshowcaseset_changelist'))
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        # Regression: the old is_active_badge passed a constant-only template
        # to format_html(), raising TypeError and returning HTTP 500.
        self.assertIn('ACTIVE', body)
        self.assertNotIn('Server Error (500)', body)
        for field in HERO_FIELDS:
            self.assertIn(getattr(showcase, field).url, body)

    def test_django_login_page_uses_lowest_id_active_set(self):
        first = self.make_set('First', active=True)
        second = self.make_set('Second', active=False)
        # Legacy multi-active data: the login page must not pick randomly.
        HeroShowcaseSet.objects.filter(pk=second.pk).update(is_active=True)

        response = Client().get(reverse('login'))
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn(first.doc_repo.url, body)
        self.assertNotIn(second.doc_repo.url, body)

    def test_change_form_loads_and_saves_image_replacements(self):
        showcase = self.make_set('Set A')
        url = reverse('admin:users_heroshowcaseset_change', args=[showcase.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

        response = self.client.post(
            url,
            {
                'name': 'Set A renamed',
                'is_active': 'on',
                'center_reel': _upload('replaced-reel.png'),
                'pwani_gate': _upload('replaced-gate.png'),
                'pwanimate': _upload('replaced-ai.png'),
                'doc_repo': _upload('replaced-docs.png'),
                '_save': 'Save',
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        showcase.refresh_from_db()
        self.assertEqual(showcase.name, 'Set A renamed')
        self.assertEqual(showcase.center_reel.name, 'hero_showcase/reels/replaced-reel.png')
        self.assertEqual(showcase.pwani_gate.name, 'hero_showcase/campus/replaced-gate.png')
        self.assertEqual(showcase.pwanimate.name, 'hero_showcase/ai/replaced-ai.png')
        self.assertEqual(showcase.doc_repo.name, 'hero_showcase/docs/replaced-docs.png')

    def test_activate_action_activates_only_the_selected_set(self):
        first = self.make_set('First', active=True)
        second = self.make_set('Second', active=False)
        # Simulate the legacy data state where two sets were active. Use raw
        # updates so the model's single-active enforcement does not interfere
        # with constructing the broken legacy fixture.
        HeroShowcaseSet.objects.filter(pk=first.pk).update(is_active=True)
        HeroShowcaseSet.objects.filter(pk=second.pk).update(is_active=True)
        self.assertEqual(
            set(HeroShowcaseSet.objects.filter(is_active=True).values_list('pk', flat=True)),
            {first.pk, second.pk},
        )

        response = self.client.post(
            reverse('admin:users_heroshowcaseset_changelist'),
            {
                'action': 'activate_selected',
                '_selected_action': [str(second.pk)],
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(HeroShowcaseSet.objects.filter(is_active=True).count(), 1)
        self.assertTrue(HeroShowcaseSet.objects.get(pk=second.pk).is_active)
        self.assertFalse(HeroShowcaseSet.objects.get(pk=first.pk).is_active)

    def test_activate_action_with_multiple_selection_keeps_one_active(self):
        first = self.make_set('First', active=True)
        second = self.make_set('Second', active=False)
        third = self.make_set('Third', active=False)
        HeroShowcaseSet.objects.filter(pk=first.pk).update(is_active=True)

        response = self.client.post(
            reverse('admin:users_heroshowcaseset_changelist'),
            {
                'action': 'activate_selected',
                '_selected_action': [str(second.pk), str(third.pk)],
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        active = set(HeroShowcaseSet.objects.filter(is_active=True).values_list('pk', flat=True))
        self.assertEqual(len(active), 1)
        self.assertIn(next(iter(active)), {second.pk, third.pk})
        self.assertFalse(HeroShowcaseSet.objects.get(pk=first.pk).is_active)

    def test_model_save_enforces_single_active_set(self):
        first = self.make_set('First', active=True)
        second = self.make_set('Second', active=False)
        HeroShowcaseSet.objects.filter(pk=first.pk).update(is_active=True)

        second.is_active = True
        second.save()
        self.assertEqual(HeroShowcaseSet.objects.filter(is_active=True).count(), 1)
        self.assertTrue(HeroShowcaseSet.objects.get(pk=second.pk).is_active)
        self.assertFalse(HeroShowcaseSet.objects.get(pk=first.pk).is_active)


class _BrokenURLStorage(FileSystemStorage):
    def url(self, name):
        raise RuntimeError("storage unavailable")


class HeroShowcaseAPITests(HeroShowcaseTestCase):
    def test_session_returns_configured_image_urls(self):
        showcase = self.make_set('API Set')
        response = self.client.get('/api/v1/auth/session/')
        self.assertEqual(response.status_code, 200)
        hero = response.json()['branding']['hero']
        self.assertEqual(hero['doc_repo'], showcase.doc_repo.url)
        self.assertEqual(hero['pwanimate'], showcase.pwanimate.url)
        self.assertEqual(hero['center_reel'], showcase.center_reel.url)
        self.assertEqual(hero['pwani_gate'], showcase.pwani_gate.url)

    def test_session_falls_back_when_image_url_resolution_fails(self):
        showcase = self.make_set('Broken Set')
        field = HeroShowcaseSet._meta.get_field('center_reel')
        original = field.storage
        field.storage = _BrokenURLStorage(location=self.tempdir.name)
        self.addCleanup(setattr, field, 'storage', original)
        cache.clear()

        response = self.client.get('/api/v1/auth/session/')
        self.assertEqual(response.status_code, 200)
        hero = response.json()['branding']['hero']
        # A storage failure must degrade one image, not fail the endpoint.
        self.assertEqual(hero['center_reel'], '/static/images/default_cover.jpg')
        self.assertEqual(hero['doc_repo'], showcase.doc_repo.url)

    def test_session_falls_back_when_no_set_is_active(self):
        HeroShowcaseSet.objects.update(is_active=False)
        cache.clear()
        response = self.client.get('/api/v1/auth/session/')
        self.assertEqual(response.status_code, 200)
        hero = response.json()['branding']['hero']
        self.assertEqual(hero['doc_repo'], '/static/images/default_group.jpg')
        self.assertEqual(hero['pwanimate'], '/static/images/pwanimate/pwanimate.png')
        self.assertEqual(hero['center_reel'], '/static/images/default_cover.jpg')
        self.assertEqual(hero['pwani_gate'], '/static/images/group_profile.jpg')

    def test_session_uses_lowest_id_when_legacy_data_has_multiple_active(self):
        first = self.make_set('First', active=True)
        second = self.make_set('Second', active=False)
        HeroShowcaseSet.objects.filter(pk=second.pk).update(is_active=True)
        cache.clear()
        response = self.client.get('/api/v1/auth/session/')
        self.assertEqual(response.status_code, 200)
        hero = response.json()['branding']['hero']
        self.assertEqual(hero['doc_repo'], first.doc_repo.url)