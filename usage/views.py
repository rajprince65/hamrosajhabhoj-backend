from django.contrib.auth import get_user_model
from django.db.models import Count, Exists, IntegerField, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import RestaurantMembership
from accounts.permissions import IsPlatformSuperUser
from resturents.models import Restaurant

from .models import UsageSession
from .serializers import (
    HeartbeatSerializer,
    SessionEndSerializer,
    UsageQuerySerializer,
    range_payload,
)
from .services import end_session, online_since, record_heartbeat, usage_seconds

User = get_user_model()

MAX_USERS_PER_RESTAURANT = 500


def _iso(dt):
    return dt.isoformat() if dt else None


def _presence(is_online: bool) -> str:
    return "online" if is_online else "offline"


class HeartbeatView(APIView):
    """
    POST /api/usage/heartbeat/   {"tracking_id": "<uuid>", "visible": true|false}

    Any authenticated restaurant user. Identity and restaurant come from the
    authenticated request; the body carries nothing trusted.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request):
        body = HeartbeatSerializer(data=request.data)
        body.is_valid(raise_exception=True)

        result = record_heartbeat(
            request.user,
            body.validated_data["tracking_id"],
            body.validated_data["visible"],
            restaurant=getattr(request, "restaurant", None),
        )
        if result is None:
            # Platform superusers / users without an active restaurant are not
            # tracked. 200 (not an error) so the client just stops quietly.
            return Response({"tracked": False, "status": "not_tracked"})
        return Response(
            {
                **result,
                "started_at": _iso(result["started_at"]),
                "last_seen_at": _iso(result["last_seen_at"]),
            }
        )


class SessionEndView(APIView):
    """
    POST /api/usage/session/end/   {"tracking_id": "<uuid>", "end_token": "<token>"}

    Best-effort "this tab is closing / the user logged out" notification.

    navigator.sendBeacon() cannot set an Authorization header, so this endpoint
    takes no JWT: it is authorised by `end_token`, an HMAC the heartbeat
    response handed to this very tab. The token is bound to one user + one tab
    and can do exactly one thing - end that session. It answers 204 whether or
    not anything matched, so it can't be used to probe for sessions.

    Accepts JSON or form-encoded bodies (sendBeacon sends form-encoded, which is
    a CORS "simple" request - no preflight to race against the closing page).
    """

    authentication_classes = []
    permission_classes = [AllowAny]
    parser_classes = [JSONParser, FormParser, MultiPartParser]

    def post(self, request):
        body = SessionEndSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        end_session(body.validated_data["tracking_id"], body.validated_data["end_token"])
        return Response(status=status.HTTP_204_NO_CONTENT)


class _PlatformUsageView(APIView):
    """Every usage report is platform-superuser only, enforced server-side."""

    permission_classes = [IsAuthenticated, IsPlatformSuperUser]

    def query(self, request):
        serializer = UsageQuerySerializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        return serializer.validated_data


def _active_memberships(restaurant_ref):
    """Active staff of a restaurant (active membership AND active account)."""
    return RestaurantMembership.objects.filter(
        restaurant=restaurant_ref, is_active=True, user__is_active=True
    )


class UsageSummaryView(_PlatformUsageView):
    """GET /api/usage/summary/?start_date=YYYY-MM-DD&end_date=YYYY-MM-DD"""

    def get(self, request):
        q = self.query(request)
        rng = q["range"]
        now = timezone.now()

        restaurant_ids = list(Restaurant.objects.filter(is_active=True).values_list("id", flat=True))
        per_restaurant = usage_seconds(rng, restaurant_ids=restaurant_ids, now=now)
        per_user = usage_seconds(rng, by_user=True, restaurant_ids=restaurant_ids, now=now)

        return Response(
            {
                "range": range_payload(rng),
                "total_restaurants": len(restaurant_ids),
                "restaurants_used": sum(1 for s in per_restaurant.values() if s > 0),
                # Overlapping users merged: time at least one user was using the app.
                "restaurant_usage_seconds": sum(per_restaurant.values()),
                # Concurrent users counted separately.
                "user_usage_seconds": sum(per_user.values()),
                "generated_at": _iso(now),
            }
        )


class UsageRestaurantListView(_PlatformUsageView):
    """GET /api/usage/restaurants/?start_date&end_date&search&page&page_size"""

    def get(self, request):
        q = self.query(request)
        rng, search = q["range"], q["search"]
        now = timezone.now()
        seen_after = online_since(now)

        sessions = UsageSession.objects.filter(restaurant=OuterRef("pk"))
        staff = _active_memberships(OuterRef("pk"))

        qs = (
            Restaurant.objects.filter(is_active=True)
            .annotate(
                users_count=Coalesce(
                    Subquery(
                        staff.order_by().values("restaurant")
                        .annotate(c=Count("pk")).values("c"),
                        output_field=IntegerField(),
                    ),
                    Value(0),
                ),
                last_active_at=Subquery(
                    sessions.order_by("-last_seen_at").values("last_seen_at")[:1]
                ),
                is_online=Exists(
                    UsageSession.objects.filter(
                        restaurant=OuterRef("pk"),
                        ended_at__isnull=True,
                        last_seen_at__gt=seen_after,
                    )
                ),
            )
            .order_by("name", "id")
        )

        if search:
            name_match = (
                Q(user__first_name__icontains=search)
                | Q(user__last_name__icontains=search)
                | Q(user__username__icontains=search)
                | Q(user__email__icontains=search)
            )
            qs = qs.filter(Q(name__icontains=search) | Exists(staff.filter(name_match)))

        count = qs.count()
        page, page_size = q["page"], q["page_size"]
        offset = (page - 1) * page_size
        restaurants = list(qs[offset : offset + page_size])

        seconds = usage_seconds(rng, restaurant_ids=[r.id for r in restaurants], now=now)

        return Response(
            {
                "range": range_payload(rng),
                "count": count,
                "page": page,
                "page_size": page_size,
                "results": [
                    {
                        "id": r.id,
                        "name": r.name,
                        "status": _presence(r.is_online),
                        "users_count": r.users_count,
                        "usage_seconds": seconds.get(r.id, 0),
                        "last_active_at": _iso(r.last_active_at),
                    }
                    for r in restaurants
                ],
            }
        )


class UsageRestaurantUsersView(_PlatformUsageView):
    """
    GET /api/usage/restaurants/<restaurant_id>/users/?start_date&end_date&search

    Lazily fetched when a restaurant row is expanded. Includes users with zero
    usage. `search` never filters here - it only sets `matches_search` so the
    UI can highlight the matching user.
    """

    def get(self, request, restaurant_id):
        q = self.query(request)
        rng, search = q["range"], q["search"].lower()
        now = timezone.now()
        seen_after = online_since(now)

        restaurant = get_object_or_404(Restaurant, pk=restaurant_id, is_active=True)
        per_user = usage_seconds(rng, by_user=True, restaurant_ids=[restaurant.id], now=now)
        used_user_ids = {u for (_, u) in per_user}

        staff_ids = _active_memberships(restaurant).values_list("user_id", flat=True)

        sessions = UsageSession.objects.filter(user=OuterRef("pk"), restaurant=restaurant)
        users = list(
            User.objects
            # Active staff, plus anyone removed/deactivated since who still has
            # usage in the range - so the list always reconciles with the totals.
            .filter(Q(pk__in=staff_ids) | Q(pk__in=used_user_ids))
            .annotate(
                last_active_at=Subquery(
                    sessions.order_by("-last_seen_at").values("last_seen_at")[:1]
                ),
                is_online=Exists(
                    sessions.filter(ended_at__isnull=True, last_seen_at__gt=seen_after)
                ),
            )[:MAX_USERS_PER_RESTAURANT]
        )

        # One query for all roles (users hold one membership per restaurant).
        role_by_user = {
            m.user_id: m.role.name
            for m in RestaurantMembership.objects.filter(
                restaurant=restaurant, user_id__in=[u.id for u in users], is_active=True
            ).select_related("role")
        }

        rows = []
        for u in users:
            role = role_by_user.get(u.id)
            roles = [role] if role else []
            name = u.get_full_name() or u.username
            rows.append(
                {
                    "id": u.id,
                    "name": name,
                    "role": ", ".join(roles),
                    "roles": roles,
                    "status": _presence(u.is_online),
                    "usage_seconds": per_user.get((restaurant.id, u.id), 0),
                    "last_active_at": _iso(u.last_active_at),
                    "matches_search": bool(
                        search and (search in name.lower() or search in u.username.lower())
                    ),
                }
            )
        rows.sort(key=lambda r: (-r["usage_seconds"], r["name"].lower()))

        return Response(
            {
                "range": range_payload(rng),
                "restaurant": {"id": restaurant.id, "name": restaurant.name},
                "results": rows,
            }
        )