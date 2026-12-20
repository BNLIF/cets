"""Template context for the URL-carried HWDB instance (#47): the banner flag
and the prod⇄dev switch targets rendered in explore/base.html. Plus the
watched-activity badge (#90), computed lazily so only templates that render
it (explore/base.html) pay its two small mirror queries."""

from urllib.parse import urlencode

from django.conf import settings
from django.urls import reverse
from django.utils.functional import SimpleLazyObject

from .instances import NAMESPACE_BY_INSTANCE, instance_of


def instance(request):
    def _unread():
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            return 0
        from . import activity, watches
        return watches.unread_count(instance_of(request),
                                    activity.actor_of(request))

    def _initials():
        # Proper first+last initials ("Chao Zhang" → CZ) when the full name
        # is known — whoami caches it in the session (the FNAL link itself
        # carries only the credkey). Empty string lets the template fall back
        # to its credkey/username slice.
        session = getattr(request, "session", None)
        user = getattr(request, "user", None)
        name = (session.get("fnal_full_name", "") if session is not None else "")
        if not name and user is not None and user.is_authenticated:
            name = user.get_full_name()
        words = name.split()
        if len(words) >= 2:
            return (words[0][0] + words[-1][0]).upper()
        return name[:2].upper()

    return {
        "hwdb_instance": instance_of(request),
        # the prod / dev switch: each instance's switch/ with the page it is
        # clicked on — its path under the script prefix, as resolve() takes it
        "instance_switch": {
            inst: reverse("explore:switch", current_app=ns) + "?"
                  + urlencode({"from": request.get_full_path_info()})
            for inst, ns in NAMESPACE_BY_INSTANCE.items()
        },
        "watch_unread": SimpleLazyObject(_unread),
        "user_initials": SimpleLazyObject(_initials),
        # #194: the Ops nav item shows only for the allow-listed accounts
        "is_ops_user": SimpleLazyObject(lambda: _ops(request)),
        # #274: the account menu's People item shows only for HWDB administrators
        "is_hwdb_admin": SimpleLazyObject(lambda: _hwdb_admin(request)),
    }


def _hwdb_admin(request) -> bool:
    """#274 (Chao 2026-12-19: the People page "should only be visible for
    adminstrators"): whether to show its link — an administrator of prod's
    HWDB, by what the session has of ``whoami`` or by the Explorer's copy
    of the people. No call to HWDB from here: this runs on every page;
    the page itself asks (``views.explore_people_view``)."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return False
    if request.session.get("hwdb_admin_prod") is True:
        return True
    from . import activity, people
    return people.administrator(activity.actor_of(request))


def _ops(request) -> bool:
    user = getattr(request, "user", None)
    return bool(user is not None and user.is_authenticated
                and user.get_username() in settings.OPS_USERS)
