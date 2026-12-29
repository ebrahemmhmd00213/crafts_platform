from django.contrib import admin

from .models import SupportAuditLog


@admin.register(SupportAuditLog)
class SupportAuditLogAdmin(admin.ModelAdmin):
    """سجل المراجعة للقراءة فقط: لا إضافة ولا تعديل ولا حذف حتى من لوحة الإدارة."""
    list_display = ['id', 'created_at', 'actor', 'action', 'object_type', 'object_id']
    list_filter = ['action', 'object_type']
    search_fields = ['actor__username', 'reason']
    list_select_related = ['actor']
    readonly_fields = [
        'actor', 'action', 'object_type', 'object_id', 'reason', 'data', 'created_at',
    ]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
