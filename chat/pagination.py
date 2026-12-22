from rest_framework.pagination import CursorPagination


class MessageCursorPagination(CursorPagination):
    """الأحدث أولاً. الـ cursor بيثبّت الصفحة حتى لو وصلت رسائل جديدة أثناء التصفح."""
    page_size = 30
    ordering = ('-created_at', '-id')
    page_size_query_param = 'page_size'
    max_page_size = 100