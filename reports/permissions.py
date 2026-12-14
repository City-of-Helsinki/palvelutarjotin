from rest_framework.permissions import BasePermission, DjangoModelPermissions


class IsEventAdminUser(BasePermission):
    """
    Allows access only to event admin users (Kultus Admin UI providers and staff).
    """

    def has_permission(self, request, view):
        return bool(request.user and getattr(request.user, "is_event_staff", False))


class DjangoViewModelPermissions(DjangoModelPermissions):
    """
    Extends DjangoModelPermissions to also enforce Django's `view_<model>`
    permission on GET and HEAD requests.

    By default, DRF's `DjangoModelPermissions.perms_map` maps GET and HEAD to
    `[]`. Its `get_required_permissions()` formats each `%(app_label)s` /
    `%(model_name)s` template in `perms_map[method]` using `queryset.model._meta`
    and checks them via `request.user.has_perms()`.
    See: https://www.django-rest-framework.org/api-guide/permissions/#djangomodelpermissions
    """

    # Override DRF's default empty permission lists for GET/HEAD with view_<model>
    perms_map = {
        **DjangoModelPermissions.perms_map,
        "GET": ["%(app_label)s.view_%(model_name)s"],
        "HEAD": ["%(app_label)s.view_%(model_name)s"],
    }
