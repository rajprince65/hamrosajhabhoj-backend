# orders/consumers.py
from channels.generic.websocket import AsyncJsonWebsocketConsumer


class OrderConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        user = self.scope["user"]
        if user is None or not user.is_authenticated:
            # Must accept() before close() — otherwise Channels rejects the
            # handshake at the HTTP-upgrade level and the browser never
            # sees the custom 4001 code, just a generic 1006 abnormal
            # closure. Accepting first ensures the client's onclose
            # handler actually receives 4001 and can react accordingly
            # (e.g. try a token refresh) instead of treating it as a
            # random network blip.
            await self.accept()
            await self.close(code=4001)
            return

        self.group_name = f"restaurant_{user.restaurant_id}_orders"
        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.accept()

    async def disconnect(self, close_code):
        if hasattr(self, "group_name"):
            await self.channel_layer.group_discard(self.group_name, self.channel_name)

    async def order_event(self, event):
        """Dispatch target for group_send({"type": "order.event", ...}) —
        Channels maps the dot to an underscore method name automatically."""
        await self.send_json(event["payload"])