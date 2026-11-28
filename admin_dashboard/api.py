"""JSON contracts for the React administration workspace (VADM-01).

Every endpoint reuses the exact service functions that power the Django
HTMX workspace in :mod:`admin_dashboard.views` / :mod:`admin_dashboard.services`,
so metric definitions, filters and permission boundaries stay identical on
both surfaces.

Authorization mirrors the HTML views:

* ``is_admin`` — ``is_authenticated`` AND (``is_staff`` OR ``is_superuser``)
  for every workspace endpoint; anonymous callers get 401, authenticated
  non-staff callers get 403. The HTML views redirect instead; the API
  returns explicit JSON errors so the React client can render them.
* ``revoke_user_sessions`` is superuser-only, exactly like the HTML route.
* ``feedback/user/<id>/`` is owner-scoped and open to any authenticated
  user (the Django view uses ``sender=request.user``), matching the
  user-facing ticket page that lives under ``/dashboard/``.

Unsafe methods rely on Django's session CSRF middleware, identical to
``/api/v1/settings/`` — the React client sends ``X-CSRFToken``.
"""

import json

from django.contrib.auth import get_user_model
from django.shortcuts import get_object_or_404
from django.urls import path
from django.views.decorators.http import require_GET, require_POST

from users.api_auth import _body, _error, _json
from users.services.session_service import revoke_all_user_sessions

from . import services
from .models import FeedbackReply, FeedbackTicket

User = get_user_model()


# --------------------------------------------------------------------------- gates
def _deny_unauthenticated(request):
    """401 for anonymous / pending-2FA sessions (same gate as bootstrap)."""
    from pwaninet.api_bootstrap import _auth_gate
    denied = _auth_gate(request)
    if denied is not None:
        try:
            payload = json.loads(denied.content)
            err = payload.get('error') or {}
            code = err.get('code') or 'authentication_required'
            message = err.get('message') or 'Authentication is required.'
        except Exception:
            code, message = 'authentication_required', 'Authentication is required.'
        return _error(code, message, status=denied.status_code)
    return None


def _staff_gate(request):
    """Return a denial response, or None when the caller may use the workspace."""
    denied = _deny_unauthenticated(request)
    if denied is not None:
        return denied
    user = request.user
    if not (user.is_authenticated and (user.is_staff or user.is_superuser)):
        return _error(
            'permission_denied',
            'Administrator access is required for this workspace.',
            status=403,
        )
    return None


def _superuser_gate(request):
    denied = _staff_gate(request)
    if denied is not None:
        return denied
    if not request.user.is_superuser:
        return _error(
            'permission_denied',
            'Superuser access is required for this action.',
            status=403,
        )
    return None


# --------------------------------------------------------------------------- serializers
def _iso(value):
    return value.isoformat() if value else None


def _profile_pic_url(user):
    try:
        from pwaninet.default_assets import resolve_avatar
        return resolve_avatar(user, bundled_default=False)['url']
    except Exception:
        return ''


def _full_name(user):
    full = (user.get_full_name() or '') if hasattr(user, 'get_full_name') else ''
    if 'None' not in full:
        return full
    parts = [p for p in (getattr(user, 'first_name', ''), getattr(user, 'last_name', '')) if p]
    return ' '.join(parts)


def _user_brief(user):
    if user is None:
        return None
    return {
        'id': user.pk,
        'username': user.username,
        'email': getattr(user, 'email', '') or '',
        # Some user models render unset names as the literal "None None";
        # fall back to the joined real name parts (or '') in that case.
        'full_name': _full_name(user),
        'profile_pic': _profile_pic_url(user),
        'is_staff': bool(getattr(user, 'is_staff', False)),
        'is_superuser': bool(getattr(user, 'is_superuser', False)),
    }


def _choice_pairs(choices):
    return [{'value': value, 'label': str(label)} for value, label in choices]


def _ticket_json(ticket, *, with_message=False):
    data = {
        'id': str(ticket.id),
        'subject': ticket.subject,
        'category': ticket.category,
        'category_label': ticket.get_category_display(),
        'status': ticket.status,
        'status_label': ticket.get_status_display(),
        'priority': ticket.priority,
        'sender': _user_brief(ticket.sender),
        'created_at': _iso(ticket.created_at),
        'updated_at': _iso(ticket.updated_at),
        'current_url': ticket.current_url or '',
        'device_info': ticket.device_info or '',
        'assigned_admin': _user_brief(ticket.assigned_admin) if ticket.assigned_admin_id else None,
    }
    if with_message:
        data['message'] = ticket.message
        data['admin_notes'] = ticket.admin_notes or ''
    return data


def _reply_json(reply):
    sender = reply.sender
    return {
        'id': reply.pk,
        'message': reply.message,
        'created_at': _iso(reply.created_at),
        'sender': _user_brief(sender),
        'sender_is_staff': bool(getattr(sender, 'is_staff', False)),
    }


def _display(instance, field):
    getter = getattr(instance, f'get_{field}_display', None)
    return getter() if callable(getter) else getattr(instance, field, '') or ''


def _document_row_json(row):
    doc = row['document']
    uploader = doc.uploaded_by
    return {
        'id': doc.id,
        'share_id': getattr(doc, 'share_id', None),
        'slug': getattr(doc, 'slug', '') or '',
        'title': doc.title,
        'status': doc.status,
        'status_label': _display(doc, 'status'),
        'visibility': doc.visibility,
        'visibility_label': _display(doc, 'visibility'),
        'category': getattr(doc.category, 'name', '') if getattr(doc, 'category', None) else '',
        'created_at': _iso(doc.created_at),
        'updated_at': _iso(getattr(doc, 'updated_at', None)),
        'uploader': _user_brief(uploader),
        'views_count': row['views_count'],
        'downloads_count': row['downloads_count'],
        'latest_version_id': row['latest_version_id'],
        'index_state': row['index_state'],
        'index_state_label': row['index_state_label'],
        'chunks_total': row['chunks_total'],
        'chunks_completed': row['chunks_completed'],
        'chunks_pending': row['chunks_pending'],
        'chunks_processing': row['chunks_processing'],
        'chunks_failed': row['chunks_failed'],
        'chunks_active': row['chunks_active'],
        'embedding_models': row['embedding_models'],
        'embedding_model': row['embedding_model'],
    }


def _model_catalog_json(row):
    return {
        'provider': row['provider'],
        'provider_label': row['provider_label'],
        'model_id': row['model_id'],
        'engines': row['engines'],
        'primary_of': row['primary_of'],
        'in_global_chain': row['in_global_chain'],
        'in_ladder': row['in_ladder'],
        'registered': row['registered'],
        'disabled': row['disabled'],
        'rate_limited': row['rate_limited'],
        'cooldown_remaining': row['cooldown_remaining'],
        'configured': row['configured'],
        'key_detail': row['key_detail'],
        'status': row['status'],
        'status_label': row['status_label'],
        'min_tier': row['min_tier'].pk if row.get('min_tier') else None,
        'min_tier_name': row['min_tier_name'],
        'cost_class': row['cost_class'],
        'toggleable': row['toggleable'],
        'usage_tokens': row.get('usage_tokens') or 0,
        'usage_requests': row.get('usage_requests') or 0,
        'usage_users': row.get('usage_users') or 0,
        'usage_last_used': _iso(row.get('usage_last_used')),
        'usage_share': row.get('usage_share') or 0,
    }


# --------------------------------------------------------------------------- workspace shell
@require_GET
def workspace(request):
    """Shared context for every admin page: both rails + viewer identity."""
    denied = _staff_gate(request)
    if denied is not None:
        return denied
    user = request.user
    return _json({
        'ops': services.ops_summary(),
        'engines': services.engine_health(),
        'providers': services.provider_health(),
        'registry': services.registry_health(),
        'viewer': _user_brief(user),
        # The React admin shell has no bootstrap query; expose the viewer's
        # own theme preference so it can resolve data-theme identically to
        # use-integrated-shell on every other page.
        'theme_preference': getattr(user, 'theme_preference', None) or 'system',
    })


# --------------------------------------------------------------------------- overview
@require_GET
def overview(request):
    denied = _staff_gate(request)
    if denied is not None:
        return denied
    data = services.platform_overview(days=14)
    return _json({
        'total_users': data['total_users'],
        'online_users': data['online_users'],
        'daily_active_users': data['daily_active_users'],
        'pending_reports': data['pending_reports'],
        'unread_feedback_count': data['unread_feedback_count'],
        'open_tickets_count': data['open_tickets_count'],
        'recent_feedback': [_ticket_json(t) for t in data['recent_feedback']],
        'chart_labels': data['chart_labels'],
        'growth_data': data['growth_data'],
        'active_data': data['active_data'],
    })


# --------------------------------------------------------------------------- documents
@require_GET
def documents(request):
    denied = _staff_gate(request)
    if denied is not None:
        return denied
    try:
        page = int(request.GET.get('page', 1))
    except (TypeError, ValueError):
        page = 1
    data = services.document_index_overview(
        tab=request.GET.get('tab', 'all'),
        search=request.GET.get('q', ''),
        doc_status=request.GET.get('status', ''),
        visibility=request.GET.get('visibility', ''),
        sort=request.GET.get('sort', 'newest'),
        page=page,
    )
    page_obj = data['page_obj']
    return _json({
        'summary': data['summary'],
        'tab': data['tab'],
        'search': data['search'],
        'doc_status': data['doc_status'],
        'visibility': data['visibility'],
        'sort': data['sort'],
        'tabs': [{'value': v, 'label': l, 'count': c} for v, l, c in data['tabs']],
        'status_choices': _choice_pairs(data['status_choices']),
        'visibility_choices': _choice_pairs(data['visibility_choices']),
        'sort_options': [{'value': v, 'label': l} for v, l in data['sort_options']],
        'rows': [_document_row_json(row) for row in data['rows']],
        'page': {
            'number': page_obj.number,
            'num_pages': page_obj.paginator.num_pages,
            'count': page_obj.paginator.count,
            'has_previous': page_obj.has_previous(),
            'has_next': page_obj.has_next(),
            'previous_page_number': page_obj.previous_page_number() if page_obj.has_previous() else None,
            'next_page_number': page_obj.next_page_number() if page_obj.has_next() else None,
        },
    })


@require_POST
def reindex_document(request, document_id):
    denied = _staff_gate(request)
    if denied is not None:
        return denied
    data = _body(request)
    mode = (data.get('mode') or 'ingest').strip().lower()
    info, error = services.queue_document_reindex(document_id, mode=mode)
    if error == 'not_found':
        return _error('not_found', 'Document not found.', status=404)
    if error == 'no_latest_version':
        return _error('no_latest_version', 'This document has no latest version to index.', status=409)
    if error:
        return _error('reindex_failed', f'Could not queue indexing: {error}', status=502)
    label = 'Embedding' if mode == 'embed' else 'Re-indexing'
    ver = info['version']
    task = info.get('task_id') or 'queued'
    return _json({
        'state': 'queued',
        'mode': mode,
        'message': (
            f"{label} queued for “{info['document'].title}” "
            f"(v{ver.version_number}, task {task})."
        ),
    })


# --------------------------------------------------------------------------- AI console
@require_GET
def ai_providers(request):
    denied = _staff_gate(request)
    if denied is not None:
        return denied
    provider_rows = services.provider_health()
    llm_chain = services.fallback_chain_rows('PWANIMATE_LLM_FALLBACK_CHAIN')
    vision_chain = services.fallback_chain_rows('PWANIMATE_VISION_FALLBACK_CHAIN')
    quota = services.quota_status()
    return _json({
        'providers': provider_rows,
        'engines': services.engine_health(),
        'llm_chain': llm_chain,
        'vision_chain': vision_chain,
        'quota': quota,
        'providers_ready': sum(1 for p in provider_rows if p['configured']),
        'providers_missing': sum(1 for p in provider_rows if p['state'] == 'not_configured'),
        'rungs_limited': sum(1 for p in provider_rows for e in p['models'] if e['rate_limited']),
        'rungs_total': sum(len(p['models']) for p in provider_rows),
    })


def _models_payload():
    catalog = services.model_catalog()
    usage = services.model_usage_map(days=30)
    max_tokens = 0
    for row in catalog:
        record = usage.get((row['provider'], row['model_id'])) or {}
        row['usage_tokens'] = record.get('total') or 0
        row['usage_requests'] = record.get('requests') or 0
        row['usage_users'] = record.get('users') or 0
        row['usage_last_used'] = record.get('last_used')
        max_tokens = max(max_tokens, row['usage_tokens'])
    for row in catalog:
        row['usage_share'] = round(100.0 * row['usage_tokens'] / max_tokens, 1) if max_tokens else 0
    return {
        'models': [_model_catalog_json(row) for row in catalog],
        'usage_days': 30,
        'max_usage_tokens': max_tokens,
        'registry': services.registry_health(),
        'model_counts': services.ops_summary().get('model_counts', {}),
        'model_total': services.ops_summary().get('model_total', 0),
    }


@require_GET
def ai_models(request):
    denied = _staff_gate(request)
    if denied is not None:
        return denied
    return _json(_models_payload())


@require_POST
def toggle_model(request):
    """Switch a registered model on/off. POST-only, staff-only (as HTML)."""
    denied = _staff_gate(request)
    if denied is not None:
        return denied
    data = _body(request)
    provider = (data.get('provider') or '').strip().lower()
    model_id = (data.get('model_id') or '').strip()
    raw_active = data.get('active')
    activate = raw_active in (True, 1, '1', 'true', 'on')

    if not provider or not model_id:
        offering, error = None, 'not_registered'
    else:
        offering, error = services.set_model_active(provider, model_id, activate)

    if error:
        return _error(
            'not_registered',
            f'{model_id} is not in the model registry — register it with '
            '`python manage.py seed_model_registry` before switching it.',
            status=409,
        )

    from notifications.events.publisher import EventPublisher
    from notifications.events.registry import EventActions, EventSources, EventTypes
    EventPublisher.publish(
        event_type=EventTypes.ADMIN_MODEL_TOGGLED.value,
        source=EventSources.ADMIN.value,
        action=(EventActions.ENABLED.value if activate else EventActions.DISABLED.value),
        target_type='ModelOffering',
        target_id=f'{provider}:{model_id}',
        actor=request.user,
        context_type='Model',
        context_id=f'{provider}:{model_id}',
        metadata={
            'provider': provider,
            'model_id': model_id,
            'is_active': activate,
        },
    )
    return _json({
        'state': 'toggled',
        'message': (
            f'{model_id} {"enabled" if activate else "disabled"}. '
            'Registry caches refresh within 60 seconds across workers.'
        ),
        'models': _models_payload(),
    })


@require_GET
def ai_usage(request):
    denied = _staff_gate(request)
    if denied is not None:
        return denied
    try:
        days = int(request.GET.get('days', 30))
    except (TypeError, ValueError):
        days = 30
    if days not in (7, 30, 90):
        days = 30
    usage = services.token_usage(days=days)
    payload = dict(usage)
    payload['start'] = usage['start'].isoformat() if usage.get('start') else None
    payload['by_model'] = [
        {**row, 'last_used': _iso(row.get('last_used'))} for row in usage['by_model']
    ]
    return _json(payload)


# --------------------------------------------------------------------------- governance
@require_GET
def user_logins(request):
    denied = _staff_gate(request)
    if denied is not None:
        return denied
    outcome = (request.GET.get('outcome') or 'all').strip().lower()
    search = (request.GET.get('q') or '').strip()[:60]
    try:
        days = int(request.GET.get('days', 7))
    except (TypeError, ValueError):
        days = 7
    if days not in (7, 30, 90):
        days = 7
    if outcome not in ('all', 'success', 'failed', 'new_device'):
        outcome = 'all'
    rows = services.recent_logins(days=days, outcome=outcome, search=search)
    return _json({
        'rows': [
            {**row, 'when': _iso(row.get('when'))} for row in rows
        ],
        'days': days,
        'outcome': outcome,
        'search': search,
        'outcome_options': [
            {'value': 'all', 'label': 'All'},
            {'value': 'success', 'label': 'Successful'},
            {'value': 'failed', 'label': 'Failed / blocked'},
            {'value': 'new_device', 'label': 'New devices'},
        ],
    })


def _admin_row_json(row):
    return {
        'user': _user_brief(row['user']),
        'username': row['username'],
        'email': row['email'],
        'profile_pic': row['profile_pic'],
        'is_superuser': row['is_superuser'],
        'online': row['online'],
        'last_login': _iso(row['last_login']),
        'last_seen': _iso(row['last_seen']),
        'sessions': row['sessions'],
        'devices': row['devices'],
        'two_factor': row['two_factor'],
        'current_device': row['current_device'],
        'current_location': row['current_location'],
        'current_browser': row['current_browser'],
        'current_os': row['current_os'],
        'latest_user_agent': row['latest_user_agent'],
    }


@require_GET
def admins(request):
    denied = _staff_gate(request)
    if denied is not None:
        return denied
    return _json({
        'admins': [_admin_row_json(row) for row in services.admin_roster()],
        'viewer_is_superuser': bool(request.user.is_superuser),
        'viewer_id': request.user.pk,
    })


@require_POST
def revoke_user_sessions(request, user_id):
    """Superuser-only session revocation — mirrors the HTML route exactly."""
    denied = _superuser_gate(request)
    if denied is not None:
        return denied
    target = get_object_or_404(User, id=user_id, is_staff=True)
    if target == request.user:
        return _error(
            'self_revoke',
            'That is your own account — refusing to revoke all sessions from here.',
            status=409,
        )
    revoked = revoke_all_user_sessions(target)
    return _json({
        'state': 'revoked',
        'revoked': revoked,
        'message': f'Revoked {revoked} session(s) for {target.username}.',
    })


# --------------------------------------------------------------------------- feedback (admin)
@require_GET
def feedback_inbox(request):
    denied = _staff_gate(request)
    if denied is not None:
        return denied
    status_filter = request.GET.get('status') or None
    tickets = FeedbackTicket.objects.all().order_by('-created_at')
    if status_filter:
        tickets = tickets.filter(status=status_filter)
    tickets = tickets.select_related('sender')[:200]
    return _json({
        'tickets': [_ticket_json(t) for t in tickets],
        'current_filter': status_filter,
        'status_options': _choice_pairs(FeedbackTicket.Status.choices),
    })


@require_GET
def feedback_detail(request, ticket_id):
    denied = _staff_gate(request)
    if denied is not None:
        return denied
    ticket = get_object_or_404(FeedbackTicket, id=ticket_id)

    if ticket.status == FeedbackTicket.Status.UNREAD:
        ticket.status = FeedbackTicket.Status.OPEN
        ticket.save(update_fields=['status', 'updated_at'])

    return _json({
        'ticket': _ticket_json(ticket, with_message=True),
        'replies': [_reply_json(r) for r in ticket.replies.select_related('sender')],
        'can_reply': ticket.status not in (
            FeedbackTicket.Status.RESOLVED, FeedbackTicket.Status.CLOSED,
        ),
    })


def _reply_to_ticket(request, ticket, *, is_admin_reply):
    data = _body(request)
    message = (data.get('message') or '').strip()
    if not message:
        return _error('validation_failed', 'Write a reply before sending.', status=400,
                      fields={'message': ['Write a reply before sending.']})
    if len(message) > 10000:
        return _error('validation_failed', 'Keep your reply under 10,000 characters.',
                      status=400, fields={'message': ['Keep your reply under 10,000 characters.']})

    reply = FeedbackReply.objects.create(ticket=ticket, sender=request.user, message=message)
    if is_admin_reply:
        ticket.status = FeedbackTicket.Status.IN_PROGRESS
        ticket.save(update_fields=['status', 'updated_at'])
        from notifications.events.publisher import EventPublisher
        from notifications.events.registry import EventSources
        EventPublisher.publish(
            event_type='admin.feedback.replied',
            source=EventSources.ADMIN.value,
            action='replied',
            target_type='FeedbackTicket',
            target_id=str(ticket.id),
            actor=request.user,
            context_type='Feedback',
            context_id=str(ticket.id),
            metadata={
                'user_id': ticket.sender.id,
                'ticket_id': str(ticket.id),
                'context_name': ticket.subject,
            },
        )
    else:
        # A user reply reopens the ticket for admins (same as the HTML view).
        ticket.status = FeedbackTicket.Status.OPEN
        ticket.save(update_fields=['status', 'updated_at'])
    return _json({'state': 'replied', 'reply': _reply_json(reply)})


@require_POST
def feedback_admin_reply(request, ticket_id):
    denied = _staff_gate(request)
    if denied is not None:
        return denied
    ticket = get_object_or_404(FeedbackTicket, id=ticket_id)
    if ticket.status in (FeedbackTicket.Status.RESOLVED, FeedbackTicket.Status.CLOSED):
        return _error('ticket_closed', 'This ticket is closed to new replies.', status=409)
    return _reply_to_ticket(request, ticket, is_admin_reply=True)


# --------------------------------------------------------------------------- feedback (owner)
@require_GET
def user_feedback_detail(request, ticket_id):
    """Owner-scoped ticket thread — any authenticated user, sender only."""
    denied = _deny_unauthenticated(request)
    if denied is not None:
        return denied
    ticket = get_object_or_404(
        FeedbackTicket.objects.select_related('sender'), id=ticket_id, sender=request.user,
    )
    return _json({
        'ticket': _ticket_json(ticket, with_message=True),
        'replies': [_reply_json(r) for r in ticket.replies.select_related('sender')],
        'can_reply': ticket.status not in (
            FeedbackTicket.Status.RESOLVED, FeedbackTicket.Status.CLOSED,
        ),
        'theme_preference': getattr(request.user, 'theme_preference', None) or 'system',
    })


@require_POST
def user_feedback_reply(request, ticket_id):
    denied = _deny_unauthenticated(request)
    if denied is not None:
        return denied
    ticket = get_object_or_404(FeedbackTicket, id=ticket_id, sender=request.user)
    if ticket.status in (FeedbackTicket.Status.RESOLVED, FeedbackTicket.Status.CLOSED):
        return _error('ticket_closed', 'This ticket is closed to new replies.', status=409)
    return _reply_to_ticket(request, ticket, is_admin_reply=False)


@require_POST
def feedback_submit(request):
    """JSON twin of views.submit_feedback (user-facing composer).

    Any authenticated user may submit; validation mirrors the HTML view
    exactly and publishes the same ADMIN_FEEDBACK_SUBMITTED event.
    """
    denied = _deny_unauthenticated(request)
    if denied is not None:
        return denied

    body = _body(request)
    subject = str(body.get('subject') or '').strip()
    category = str(body.get('category') or FeedbackTicket.Category.OTHER)
    message = str(body.get('message') or '').strip()
    current_url = str(body.get('current_url') or '').strip()[:500]
    device_info = request.META.get('HTTP_USER_AGENT', '')

    error_message = None
    if not subject:
        error_message = 'Add a short subject so we can identify your feedback.'
    elif len(subject) > 255:
        error_message = 'Keep the subject under 256 characters.'
    elif not message:
        error_message = 'Write a message before submitting.'
    elif len(message) > 10000:
        error_message = 'Keep your message under 10,000 characters.'
    elif category not in FeedbackTicket.Category.values:
        category = FeedbackTicket.Category.OTHER

    if error_message:
        return _error('validation_failed', error_message, status=400,
                      category_choices=_choice_pairs(FeedbackTicket.Category.choices))

    ticket = FeedbackTicket.objects.create(
        sender=request.user,
        subject=subject,
        category=category,
        message=message,
        current_url=current_url,
        device_info=device_info,
    )
    from notifications.events.publisher import EventPublisher
    from notifications.events.registry import EventSources, EventTypes
    EventPublisher.publish(
        event_type=EventTypes.ADMIN_FEEDBACK_SUBMITTED.value,
        source=EventSources.ADMIN.value,
        action='submitted',
        target_type='FeedbackTicket',
        target_id=str(ticket.id),
        actor=request.user,
        context_type='FeedbackTicket',
        context_id=str(ticket.id),
        audience='ADMINISTRATORS',
        metadata={
            'ticket_id': str(ticket.id),
            'context_name': ticket.subject,
        },
    )
    return _json({'state': 'submitted', 'ticket': _ticket_json(ticket)})


# --------------------------------------------------------------------------- urls
app_name = 'admin_api'

urlpatterns = [
    path('workspace/', workspace, name='workspace'),
    path('overview/', overview, name='overview'),
    path('documents/', documents, name='documents'),
    path('documents/<int:document_id>/reindex/', reindex_document, name='reindex_document'),
    path('ai/providers/', ai_providers, name='ai_providers'),
    path('ai/models/', ai_models, name='ai_models'),
    path('ai/models/toggle/', toggle_model, name='toggle_model'),
    path('ai/usage/', ai_usage, name='ai_usage'),
    path('logins/', user_logins, name='user_logins'),
    path('admins/', admins, name='admins'),
    path('admins/<int:user_id>/revoke-sessions/', revoke_user_sessions, name='revoke_user_sessions'),
    # User-scoped ticket routes MUST precede the admin detail route shape.
    path('feedback/user/<uuid:ticket_id>/', user_feedback_detail, name='user_feedback_detail'),
    path('feedback/user/<uuid:ticket_id>/reply/', user_feedback_reply, name='user_feedback_reply'),
    path('feedback/', feedback_inbox, name='feedback_inbox'),
    path('feedback/submit/', feedback_submit, name='feedback_submit'),
    path('feedback/<uuid:ticket_id>/', feedback_detail, name='feedback_detail'),
    path('feedback/<uuid:ticket_id>/reply/', feedback_admin_reply, name='feedback_admin_reply'),
]
