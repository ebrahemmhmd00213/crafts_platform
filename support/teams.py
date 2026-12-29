"""
صلاحيات الدعم الفني وفرقه: مكان واحد بيتعرّف فيه كل حاجة.

  - PERMISSIONS: كل صلاحية واسمها بالعربي (بتتحوّل لصلاحيات Django في الـ migration)
  - TEAMS: كل فريق (Group) وصلاحياته

قاعدة التسمية:
  view_*      متابعة (قراءة فقط)
  manage_* / moderate_*   تصحيح أخطاء (كل إجراء بيتسجّل في سجل المراجعة بسبب إجباري)
"""

PERMISSIONS = {
    'view_orders': 'متابعة الطلبات',
    'manage_orders': 'إلغاء طلب عالق أو بيه خطأ',
    'view_offers': 'متابعة العروض',
    'manage_offers': 'حذف عرض مخالف',
    'view_chat': 'قراءة المحادثات (كل قراءة بتتسجّل)',
    'view_reviews': 'متابعة التقييمات',
    'moderate_reviews': 'حذف تقييم مخالف',
    'view_commissions': 'متابعة العمولات',
    'manage_commissions': 'تعليم عمولة مدفوعة أو إلغاؤها',
    'view_audit_log': 'عرض سجل مراجعة إجراءات الدعم',
}

TEAMS = {
    # متابعة كل حاجة من غير أي تعديل (مستوى أول)
    'support_viewer': [
        'view_orders', 'view_offers', 'view_chat', 'view_reviews', 'view_commissions',
    ],
    # فريق لكل مجال: متابعة + تصحيح أخطاء المجال ده بس
    'support_orders': ['view_orders', 'manage_orders'],
    'support_offers': ['view_offers', 'manage_offers'],
    'support_chat': ['view_chat'],
    'support_reviews': ['view_reviews', 'moderate_reviews'],
    'support_commissions': ['view_commissions', 'manage_commissions'],
    # المسؤول: كل حاجة + سجل المراجعة
    'support_lead': list(PERMISSIONS),
}
