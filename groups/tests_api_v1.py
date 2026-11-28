"""VGR-01 — contract tests for the additive /groups/api/v1/ JSON API."""
import json

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from groups.models import (
    Group, GroupJoinRequest, GroupPhotoLike, JoinPolicy, JoinRequestStatus,
    Membership, MembershipRole, MembershipStatus, PostVisibility,
)

User = get_user_model()


def _url(name, **kwargs):
    return reverse(f'groups:{name}', kwargs=kwargs)


class ApiV1Base(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username='admin1', email='a@x.com', password='pw')
        self.member = User.objects.create_user(
            username='member1', email='m@x.com', password='pw')
        self.outsider = User.objects.create_user(
            username='out1', email='o@x.com', password='pw')
        self.group = Group.objects.create(
            name='Test Squad', created_by=self.admin,
            description='hello', join_policy=JoinPolicy.OPEN)
        Membership.objects.create(
            user=self.admin, group=self.group,
            role=MembershipRole.ADMIN, status=MembershipStatus.APPROVED)
        Membership.objects.create(
            user=self.member, group=self.group,
            role=MembershipRole.MEMBER, status=MembershipStatus.APPROVED)

    def _get(self, user, name, **kwargs):
        self.client.force_login(user)
        return self.client.get(_url(name, **kwargs))

    def _post(self, user, name, data=None, **kwargs):
        self.client.force_login(user)
        return self.client.post(
            _url(name, **kwargs), data=data or {},
            content_type='application/json')


class DashboardApiTest(ApiV1Base):
    def test_dashboard_returns_groups(self):
        resp = self._get(self.member, 'api_v1_groups_dashboard')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data['version'], 1)
        self.assertEqual(data['account_id'], str(self.member.pk))
        self.assertTrue(any(
            g['id'] == str(self.group.id) for g in data['your_groups']))
        self.assertIn('discover_groups', data)
        self.assertIn('recent_searches', data)

    def test_dashboard_requires_auth(self):
        resp = self.client.get(_url('api_v1_groups_dashboard'))
        self.assertEqual(resp.status_code, 401)


class GroupCollectionApiTest(ApiV1Base):
    def test_list_groups(self):
        resp = self._get(self.outsider, 'api_v1_groups_collection')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(any(
            g['id'] == str(self.group.id) for g in data['results']))

    def test_search_groups(self):
        resp = self._get(self.outsider, 'api_v1_groups_collection')
        # exercise q param path
        self.client.force_login(self.outsider)
        resp = self.client.get(_url('api_v1_groups_collection') + '?q=Squad')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(any(
            g['name'] == 'Test Squad' for g in data['results']))

    def test_create_group(self):
        resp = self._post(self.outsider, 'api_v1_groups_collection',
                          {'name': 'New Squad', 'description': 'd',
                           'join_policy': 'open'})
        self.assertEqual(resp.status_code, 201)
        group = Group.objects.get(name='New Squad')
        mem = Membership.objects.get(group=group, user=self.outsider)
        self.assertEqual(mem.role, MembershipRole.ADMIN)
        self.assertEqual(mem.status, MembershipStatus.APPROVED)

    def test_create_group_duplicate_name(self):
        resp = self._post(self.outsider, 'api_v1_groups_collection',
                          {'name': 'Test Squad'})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('name', resp.json()['error'].get('fields', {}))

    def test_create_group_requires_name(self):
        resp = self._post(self.outsider, 'api_v1_groups_collection', {})
        self.assertEqual(resp.status_code, 400)


class GroupDetailApiTest(ApiV1Base):
    def test_detail_member_payload(self):
        resp = self._get(self.member, 'api_v1_group_detail',
                         pk=self.group.id)
        self.assertEqual(resp.status_code, 200)
        group = resp.json()['group']
        self.assertEqual(group['name'], 'Test Squad')
        self.assertTrue(group['membership']['is_member'])
        self.assertEqual(group['membership']['role'], 'MEMBER')
        self.assertIn('posts', group)
        self.assertIn('pending_join_requests', group)
        self.assertIsNotNone(group['chat_url'])

    def test_detail_admin_sees_requests(self):
        GroupJoinRequest.objects.create(
            user=self.outsider, group=self.group,
            status=JoinRequestStatus.PENDING)
        resp = self._get(self.admin, 'api_v1_group_detail', pk=self.group.id)
        self.assertEqual(len(resp.json()['group']['pending_join_requests']), 1)

    def test_detail_nonmember_no_requests(self):
        GroupJoinRequest.objects.create(
            user=self.outsider, group=self.group,
            status=JoinRequestStatus.PENDING)
        resp = self._get(self.outsider, 'api_v1_group_detail', pk=self.group.id)
        group = resp.json()['group']
        self.assertFalse(group['membership']['is_member'])
        self.assertEqual(group['pending_join_requests'], [])
        self.assertIsNone(group['chat_url'])

    def test_detail_404(self):
        resp = self._get(self.member, 'api_v1_group_detail', pk=99999)
        self.assertEqual(resp.status_code, 404)


class GroupPostsApiTest(ApiV1Base):
    def test_posts_requires_membership(self):
        resp = self._get(self.outsider, 'api_v1_group_posts', pk=self.group.id)
        self.assertEqual(resp.status_code, 403)

    def test_posts_member_empty(self):
        resp = self._get(self.member, 'api_v1_group_posts', pk=self.group.id)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data['results'], [])
        self.assertEqual(data['total'], 0)


class GroupMembersApiTest(ApiV1Base):
    def test_members_list(self):
        resp = self._get(self.member, 'api_v1_group_members', pk=self.group.id)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data['total'], 2)
        roles = [r['role'] for r in data['results']]
        self.assertEqual(roles[0], 'ADMIN')  # officials first

    def test_members_nonmember_denied(self):
        resp = self._get(self.outsider, 'api_v1_group_members',
                         pk=self.group.id)
        self.assertEqual(resp.status_code, 403)

    def test_members_search(self):
        resp = self._get(self.member, 'api_v1_group_members', pk=self.group.id)
        self.client.force_login(self.member)
        resp = self.client.get(
            _url('api_v1_group_members', pk=self.group.id) + '?q=admin')
        self.assertEqual(resp.json()['total'], 1)


class GroupJoinRequestsApiTest(ApiV1Base):
    def test_admin_only(self):
        resp = self._get(self.member, 'api_v1_group_join_requests',
                         pk=self.group.id)
        self.assertEqual(resp.status_code, 403)

    def test_admin_lists_pending(self):
        GroupJoinRequest.objects.create(
            user=self.outsider, group=self.group,
            status=JoinRequestStatus.PENDING)
        resp = self._get(self.admin, 'api_v1_group_join_requests',
                         pk=self.group.id)
        self.assertEqual(len(resp.json()['results']), 1)


class GroupInvitationsApiTest(ApiV1Base):
    def test_invitations_shape(self):
        from django.utils import timezone
        from datetime import timedelta
        from groups.models import GroupInvitation
        GroupInvitation.objects.create(
            group=self.group, inviter=self.admin, invitee=self.outsider,
            status='PENDING', expires_at=timezone.now() + timedelta(days=7))
        resp = self._get(self.admin, 'api_v1_group_invitations',
                         pk=self.group.id)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(len(data['sent']), 1)
        self.assertEqual(len(data['received']), 0)
        self.assertEqual(data['sent'][0]['user']['username'], 'out1')


class GroupPhotoApiTest(ApiV1Base):
    def test_photo_state(self):
        resp = self._get(self.member, 'api_v1_group_photo',
                         pk=self.group.id, photo_type='group')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data['photo_type'], 'group')
        self.assertEqual(data['likes_count'], 0)
        self.assertFalse(data['is_liked'])

    def test_photo_nonmember_denied(self):
        resp = self._get(self.outsider, 'api_v1_group_photo',
                         pk=self.group.id, photo_type='cover')
        self.assertEqual(resp.status_code, 403)

    def test_photo_like_counted(self):
        GroupPhotoLike.objects.create(
            user=self.admin, group=self.group, photo_type='group')
        resp = self._get(self.member, 'api_v1_group_photo',
                         pk=self.group.id, photo_type='group')
        data = resp.json()
        self.assertEqual(data['likes_count'], 1)
        self.assertFalse(data['is_liked'])


class GroupUpdateApiTest(ApiV1Base):
    def test_member_cannot_edit(self):
        resp = self.client.patch(
            _url('api_v1_group_detail', pk=self.group.id),
            data=json.dumps({'description': 'new'}),
            content_type='application/json')
        self.client.force_login(self.member)
        resp = self.client.patch(
            _url('api_v1_group_detail', pk=self.group.id),
            data=json.dumps({'description': 'new'}),
            content_type='application/json')
        self.assertEqual(resp.status_code, 403)

    def test_admin_can_edit_details(self):
        self.client.force_login(self.admin)
        resp = self.client.patch(
            _url('api_v1_group_detail', pk=self.group.id),
            data=json.dumps({'description': 'updated desc',
                             'join_policy': 'approval'}),
            content_type='application/json')
        self.assertEqual(resp.status_code, 200)
        self.group.refresh_from_db()
        self.assertEqual(self.group.description, 'updated desc')
        self.assertEqual(self.group.join_policy, 'approval')

    def test_privacy_fields_admin_only(self):
        self.client.force_login(self.member)
        resp = self.client.patch(
            _url('api_v1_group_detail', pk=self.group.id),
            data=json.dumps({'post_visibility': 'everyone'}),
            content_type='application/json')
        self.assertEqual(resp.status_code, 403)

    def test_admin_privacy_update(self):
        self.client.force_login(self.admin)
        resp = self.client.patch(
            _url('api_v1_group_detail', pk=self.group.id),
            data=json.dumps({'post_visibility': 'everyone',
                             'edit_permission': 'admins_moderators',
                             'invite_permission': 'all_members'}),
            content_type='application/json')
        self.assertEqual(resp.status_code, 200)
        self.group.refresh_from_db()
        self.assertEqual(self.group.post_visibility, PostVisibility.EVERYONE)
        self.assertEqual(self.group.invite_permission, 'all_members')

    def test_invalid_enum_rejected(self):
        self.client.force_login(self.admin)
        resp = self.client.patch(
            _url('api_v1_group_detail', pk=self.group.id),
            data=json.dumps({'join_policy': 'bogus'}),
            content_type='application/json')
        self.assertEqual(resp.status_code, 400)


class GroupChatApiTest(ApiV1Base):
    def test_member_gets_conversation(self):
        resp = self._get(self.member, 'api_v1_group_chat', pk=self.group.id)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn('url', data)
        self.assertIn('conversation', data['url'])

    def test_nonmember_denied(self):
        resp = self._get(self.outsider, 'api_v1_group_chat', pk=self.group.id)
        self.assertEqual(resp.status_code, 403)
