# orders/middleware.py
from urllib.parse import parse_qs

from channels.db import database_sync_to_async
from django.contrib.auth import get_user_model
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from rest_framework_simplejwt.tokens import AccessToken


class JWTAuthMiddleware:
    """Authenticates a WebSocket handshake using the same access token
    the frontend already sends as `Authorization: Bearer` on REST calls,
    passed here as `?token=` since browsers can't set headers on a WS
    handshake. Mirrors what JWTAuthentication does for DRF, just for a
    protocol DRF's authentication classes never see."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        query_string = parse_qs(scope["query_string"].decode())
        token = query_string.get("token", [None])[0]
        scope["user"] = await self._get_user(token)
        return await self.app(scope, receive, send)

    @database_sync_to_async
    def _get_user(self, token: str | None):
        if not token:
            return None
        try:
            validated = AccessToken(token)  # verifies signature + expiry against SIMPLE_JWT settings
        except (InvalidToken, TokenError):
            return None
        User = get_user_model()
        try:
            return User.objects.select_related("restaurant").get(pk=validated["user_id"])
        except User.DoesNotExist:
            return None