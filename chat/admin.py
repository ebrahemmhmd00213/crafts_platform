from django.contrib import admin
from .models import Conversation, Message


@admin.register(Conversation)
class ConversationAdmin(admin.ModelAdmin):
    list_display = ['id', 'order', 'customer', 'technician', 'created_at', 'updated_at']
    search_fields = ['order__title', 'customer__username', 'technician__username']
    list_select_related = ['order', 'customer', 'technician']
    readonly_fields = ['order', 'customer', 'technician', 'created_at', 'updated_at']

    def has_add_permission(self, request):
        return False


@admin.register(Message)
class MessageAdmin(admin.ModelAdmin):
    list_display = ['id', 'conversation', 'sender', 'is_read', 'created_at']
    list_filter = ['is_read']
    search_fields = ['content', 'sender__username']
    list_select_related = ['conversation', 'sender']
    readonly_fields = [
        'conversation', 'sender', 'content', 'is_read', 'created_at', 'updated_at',
    ]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False