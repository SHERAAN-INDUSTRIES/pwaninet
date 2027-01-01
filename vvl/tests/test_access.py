from django.contrib.auth import get_user_model
from django.test import TestCase

from vvl import access, services
from vvl.models import VvlDocument

User = get_user_model()


class AccessPolicyTest(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='o', password='x')
        self.other = User.objects.create_user(username='u', password='x')
        self.doc = services.create_document(
            title='D', owner=self.owner, visibility='private')
        self.anon = type('A', (), {'is_authenticated': False, 'pk': None})()

    def test_owner_allowed_private(self):
        self.assertTrue(access.can_read(self.owner, self.doc).allowed)

    def test_other_denied_private(self):
        d = access.can_read(self.other, self.doc)
        self.assertFalse(d.allowed)
        self.assertEqual('private', d.reason)

    def test_public_unapproved_denied_for_anonymous(self):
        self.doc.visibility = 'public'
        self.doc.save()
        self.assertFalse(access.can_read(self.anon, self.doc).allowed)
        self.assertEqual('publication_unapproved',
                         access.can_read(self.anon, self.doc).reason)

    def test_public_approved_allowed_for_anonymous(self):
        self.doc.visibility = 'public'
        self.doc.moderation_state = VvlDocument.ModerationState.APPROVED
        self.doc.save()
        self.assertTrue(access.can_read(self.anon, self.doc).allowed)

    def test_deleted_denies_everyone(self):
        self.doc.status = VvlDocument.LifecycleStatus.DELETED
        self.doc.save()
        self.assertFalse(access.can_read(self.owner, self.doc).allowed)

    def test_quarantined_denies_content_for_everyone(self):
        self.doc.moderation_state = VvlDocument.ModerationState.QUARANTINED
        self.doc.save()
        self.assertFalse(access.can_read(self.other, self.doc).allowed)
        self.assertFalse(access.can_read(self.owner, self.doc).allowed)
        self.assertTrue(access.can_expose(
            self.owner, self.doc, surface='management').allowed)

    def test_unlisted_requires_share_ref(self):
        """F-09: unlisted = share_ref possession only, for everyone."""
        self.doc.visibility = 'unlisted'
        self.doc.save()
        self.assertFalse(access.can_read(self.anon, self.doc).allowed)
        self.assertFalse(access.can_read(self.other, self.doc).allowed)
        # authenticated without share_ref still denied
        self.assertFalse(
            access.can_read(self.other, self.doc,
                            share_ref='not-the-ref').allowed)
        # correct share_ref allows even anonymous
        self.assertTrue(access.can_read(
            self.anon, self.doc,
            share_ref=str(self.doc.share_ref)).allowed)
        self.assertTrue(access.can_read(
            self.other, self.doc,
            share_ref=str(self.doc.share_ref)).allowed)

    def test_unlisted_owner_and_grant_still_work(self):
        self.doc.visibility = 'unlisted'
        self.doc.save()
        self.assertTrue(access.can_read(self.owner, self.doc).allowed)
        from vvl.models import VvlAccessGrant
        VvlAccessGrant.objects.create(
            document=self.doc, subject_kind='user',
            subject_id=self.other.pk, permission='read')
        self.assertTrue(access.can_read(self.other, self.doc).allowed)

    def test_explicit_grant_allows(self):
        from vvl.models import VvlAccessGrant
        VvlAccessGrant.objects.create(
            document=self.doc, subject_kind='user',
            subject_id=self.other.pk, permission='read')
        self.assertTrue(access.can_read(self.other, self.doc).allowed)

    def test_expired_grant_denies(self):
        from datetime import timedelta
        from django.utils import timezone
        from vvl.models import VvlAccessGrant
        VvlAccessGrant.objects.create(
            document=self.doc, subject_kind='user',
            subject_id=self.other.pk, permission='read',
            expires_at=timezone.now() - timedelta(days=1))
        self.assertFalse(access.can_read(self.other, self.doc).allowed)

    def test_group_grant_only_matches_members(self):
        """F-02: group grants require real group membership."""
        from django.contrib.auth.models import Group
        from vvl.models import VvlAccessGrant
        grp = Group.objects.create(name='vvl-readers')
        other_grp = Group.objects.create(name='vvl-others')
        VvlAccessGrant.objects.create(
            document=self.doc, subject_kind='group',
            subject_id=grp.pk, permission='read')
        # non-member denied
        self.assertFalse(access.can_read(self.other, self.doc).allowed)
        # member allowed
        self.other.groups.add(grp)
        self.assertTrue(access.can_read(self.other, self.doc).allowed)
        # member of a DIFFERENT group still denied
        self.other.groups.remove(grp)
        self.other.groups.add(other_grp)
        self.assertFalse(access.can_read(self.other, self.doc).allowed)

    def test_institution_grant_never_matches(self):
        """F-02: institution grants fail closed until Phase-5 taxonomy."""
        from vvl.models import VvlAccessGrant
        VvlAccessGrant.objects.create(
            document=self.doc, subject_kind='institution',
            subject_id=self.other.pk, permission='read')
        self.assertFalse(access.can_read(self.other, self.doc).allowed)
        # owner unaffected
        self.assertTrue(access.can_read(self.owner, self.doc).allowed)
