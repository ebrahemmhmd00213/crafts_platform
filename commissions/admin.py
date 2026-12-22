from django.contrib import admin
from .models import Commission
from .services import mark_commission_paid


@admin.register(Commission)
class CommissionAdmin(admin.ModelAdmin):
    list_display = ['id', 'order', 'technician', 'amount', 'status', 'paid_at', 'created_at']
    list_filter = ['status']
    search_fields = ['order__title', 'technician__username']
    list_select_related = ['order', 'technician']
    readonly_fields = [
        'order', 'technician', 'amount', 'status',
        'paid_at', 'created_at', 'updated_at',
    ]
    actions = ['mark_selected_paid']

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.action(description='تعليم العمولات المحددة كمدفوعة')
    def mark_selected_paid(self, request, queryset):
        done = 0
        for commission in queryset:
            try:
                mark_commission_paid(commission.pk)
                done += 1
            except ValueError:
                pass            # مدفوعة أو ملغاة: نتجاهلها
        self.message_user(request, f'تم تعليم {done} عمولة كمدفوعة')