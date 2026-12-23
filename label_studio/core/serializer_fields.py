from rest_framework.exceptions import PermissionDenied
from rest_framework.serializers import PrimaryKeyRelatedField


class PermittedRelatedField(PrimaryKeyRelatedField):
    """Reject references in a request body to objects the requesting user cannot access."""

    def to_internal_value(self, data):
        obj = super().to_internal_value(data)
        request = self.context.get('request')
        if request and hasattr(obj, 'has_permission') and not obj.has_permission(request.user):
            raise PermissionDenied()
        return obj
