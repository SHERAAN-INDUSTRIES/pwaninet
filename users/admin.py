import logging

from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin
from django.utils.html import format_html
from ops.admin import OpsAccessFilter, OpsAccessForm
from .models import GoogleAccount, HeroShowcaseSet, RecoveryCode, SocialAccount, User, UserTwoFactor

logger = logging.getLogger(__name__)

class TheUserAdmin(UserAdmin):
    form = OpsAccessForm
    fieldsets = UserAdmin.fieldsets + (
        ('Profile', {'fields': ('course', 'year', 'global_role', 'profile_pic', 'cover_photo', 'bio')}),
        ('Academic setup', {'fields': ('institution', 'programme', 'academic_level', 'academic_year', 'semester')}),
        ('Operations Center', {
            'fields': ('ops_view_ops', 'ops_manage_services', 'ops_emergency'),
            'description': 'Dedicated infrastructure permissions for the '
                           'read-only Operations Center. is_staff alone does '
                           'not grant access; check only the accounts that '
                           'should see host and service telemetry.',
        }),
    )

    add_fieldsets = UserAdmin.add_fieldsets + (
        ('Profile', {'fields': ('course', 'year', 'global_role')}),
    )

    list_display = ['first_name', 'second_name', 'last_name', 'username', 'email', 'global_role', 'is_staff']
    list_filter = list(UserAdmin.list_filter) + ['global_role', 'institution', 'course', 'year', 'is_staff', OpsAccessFilter]

admin.site.register(User, TheUserAdmin)


@admin.register(UserTwoFactor)
class UserTwoFactorAdmin(admin.ModelAdmin):
    list_display = ('username', 'status', 'enrolled_at', 'updated_at')
    list_filter = ('is_enabled',)
    search_fields = ('user__username', 'user__email')
    actions = ('reset_two_factor',)
    readonly_fields = ('user', 'is_enabled', 'enrolled_at', 'last_used_timestep', 'created_at', 'updated_at')

    def username(self, obj):
        return obj.user.username
    username.short_description = 'User'

    def status(self, obj):
        return 'enabled' if obj.is_enabled else 'pending'
    status.short_description = 'Status'

    def reset_two_factor(self, request, queryset):
        from users.services.two_factor_service import disable_two_factor
        import logging
        reset_log = logging.getLogger('users.auth')
        count = 0
        for two_factor in queryset.select_related('user'):
            username = two_factor.user.username
            if disable_two_factor(two_factor.user):
                count += 1
                reset_log.warning(
                    f"[SECURITY-2FA] ADMIN RESET: 2FA reset for user '{username}' by admin '{request.user.username}'"
                )
        self.message_user(request, f"2FA reset for {count} account(s). Recovery codes purged.")
    reset_two_factor.short_description = "Reset 2FA (disable + purge recovery codes)"

    def _superuser(self, request):
        return request.user.is_superuser

    def has_module_permission(self, request):
        return self._superuser(request)

    def has_view_permission(self, request, obj=None):
        return self._superuser(request)

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return self._superuser(request)

    def has_delete_permission(self, request, obj=None):
        return self._superuser(request)


@admin.register(RecoveryCode)
class RecoveryCodeAdmin(admin.ModelAdmin):
    list_display = ('username', 'is_consumed', 'consumed_at', 'created_at')
    list_filter = ('is_consumed',)
    search_fields = ('user__username',)

    def username(self, obj):
        return obj.user.username
    username.short_description = 'User'

    def _superuser(self, request):
        return request.user.is_superuser

    def has_module_permission(self, request):
        return self._superuser(request)

    def has_view_permission(self, request, obj=None):
        return self._superuser(request)

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return self._superuser(request)


@admin.register(HeroShowcaseSet)
class HeroShowcaseSetAdmin(admin.ModelAdmin):
    list_display = ('name', 'is_active', 'is_active_badge', 'preview_center', 'preview_gate', 'preview_ai', 'preview_doc', 'created_at')
    list_editable = ('is_active',)
    list_filter = ('is_active',)
    search_fields = ('name',)

    # ── image previews ──────────────────────────────────────────────
    def _preview(self, image, width, height):
        if not image:
            return '-'
        try:
            url = image.url
        except Exception:
            return '-'
        return format_html(
            '<img src="{}" style="width:{}px;height:{}px;object-fit:cover;border-radius:6px" />',
            url, width, height,
        )

    def preview_center(self, obj):
        return self._preview(obj.center_reel, 30, 50)
    preview_center.short_description = 'Reel'

    def preview_gate(self, obj):
        return self._preview(obj.pwani_gate, 50, 35)
    preview_gate.short_description = 'Campus Gate'

    def preview_ai(self, obj):
        return self._preview(obj.pwanimate, 32, 50)
    preview_ai.short_description = 'PwaniMate'

    def preview_doc(self, obj):
        return self._preview(obj.doc_repo, 35, 40)
    preview_doc.short_description = 'Doc Repo'

    # ── active-set identification ───────────────────────────────────
    def is_active_badge(self, obj):
        if obj.is_active:
            # format_html() requires at least one interpolated value; passing
            # a constant-only template raised TypeError and 500'd the changelist.
            return format_html(
                '<span style="color:green; font-weight:bold;">{}</span>',
                'ACTIVE',
            )
        return '-'
    is_active_badge.short_description = 'Status'

    # ── bulk actions ──────────────────────────────────────────────
    actions = ('activate_selected', 'deactivate_selected',)

    def activate_selected(self, request, queryset):
        """Activate one showcase set and deactivate every other set.

        The action label promises that only the first selected set stays
        active. Enforce that invariant in one transaction so a bulk selection
        cannot leave multiple active sets (or none) behind. The model save
        also enforces the invariant for inline/list edits and direct saves.
        """
        from django.db import transaction
        selected = list(queryset)
        with transaction.atomic():
            HeroShowcaseSet.objects.update(is_active=False)
            if selected:
                chosen = selected[0]
                chosen.is_active = True
                chosen.save(update_fields=['is_active'])
                if len(selected) > 1:
                    self.message_user(
                        request,
                        f"Activated '{chosen.name}'. The other {len(selected) - 1} "
                        "selected set(s) were left inactive so exactly one set remains active.",
                        messages.WARNING,
                    )
                logger.info(
                    "Hero showcase set '%s' (id=%s) activated by admin '%s'",
                    chosen.name, chosen.pk, request.user.username,
                )
            else:
                self.message_user(request, "No showcase sets were selected.", messages.WARNING)
    activate_selected.short_description = "Activate selected sets (keeps first active)"

    def deactivate_selected(self, request, queryset):
        """Deactivate the selected sets and refresh the public branding payload."""
        from django.db import transaction
        with transaction.atomic():
            queryset.update(is_active=False)
        transaction.on_commit(HeroShowcaseSet.invalidate_branding_cache)
        logger.info(
            "Hero showcase sets deactivated by admin '%s': %s",
            request.user.username, list(queryset.values_list('pk', flat=True)),
        )
    deactivate_selected.short_description = "Deactivate selected sets"

    # ── deletion safety ───────────────────────────────────────────
    def has_delete_permission(self, request, obj=None):
        """Prevent deletion of the active set unless a replacement is chosen."""
        if obj is not None and obj.is_active:
            # Allow deletion only if the user confirms they understand the
            # risk, or if a replacement is being selected simultaneously.
            # For simplicity, we block deletion of the active set entirely.
            return False
        return super().has_delete_permission(request, obj)

@admin.register(SocialAccount)
class SocialAccountAdmin(admin.ModelAdmin):
    list_display = ('username', 'provider', 'provider_uid', 'email', 'email_verified', 'link_method', 'created_at', 'last_login_at')
    list_filter = ('provider', 'email_verified', 'link_method')
    search_fields = ('user__username', 'user__email', 'email', 'provider_uid')
    readonly_fields = ('user', 'provider', 'provider_uid', 'email', 'email_verified', 'extra_data', 'link_method', 'created_at', 'last_login_at')

    def username(self, obj):
        return obj.user.username
    username.short_description = 'User'

    def has_add_permission(self, request):
        return False


@admin.register(GoogleAccount)
class GoogleAccountAdmin(admin.ModelAdmin):
    list_display = ('username', 'email', 'email_verified', 'link_method', 'created_at', 'last_login_at')
    list_filter = ('email_verified', 'link_method')
    search_fields = ('user__username', 'user__email', 'email', 'sub')
    readonly_fields = ('user', 'sub', 'email', 'email_verified', 'hosted_domain', 'link_method', 'created_at', 'last_login_at')

    def username(self, obj):
        return obj.user.username
    username.short_description = 'User'

    def has_add_permission(self, request):
        return False
