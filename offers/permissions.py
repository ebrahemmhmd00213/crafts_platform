# offers/permissions.py
from rest_framework import permissions


from accounts.permissions import (  # noqa: F401
    IsApprovedTechnician,
    IsCustomer,
    IsTechnician,
)

class IsOfferOwner(permissions.BasePermission):
    def has_object_permission(self, request, view, obj):
        return getattr(obj, 'technician_id', None) == request.user.id


class IsOfferOrderOwner(permissions.BasePermission):
    def has_object_permission(self, request, view, obj):
        return getattr(getattr(obj, 'order', None), 'customer_id', None) == request.user.id