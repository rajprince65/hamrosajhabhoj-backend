from django.urls import path

from . import views

app_name = "room"

urlpatterns = [
    # ── Settings ──────────────────────────────────────────────────────────
    path("settings/", views.RoomSettingsView.as_view(), name="settings"),

    # ── Room types ────────────────────────────────────────────────────────
    path("types/",        views.RoomTypeListCreateView.as_view(), name="room-type-list"),
    path("types/<int:pk>/", views.RoomTypeDetailView.as_view(),   name="room-type-detail"),

    # ── Rooms ─────────────────────────────────────────────────────────────
    path("rooms/",           views.RoomListCreateView.as_view(), name="room-list"),
    path("rooms/<uuid:pk>/", views.RoomDetailView.as_view(),     name="room-detail"),
    path(
        "rooms/<uuid:pk>/status/",
        views.RoomStatusUpdateView.as_view(),
        name="room-status",
    ),
    path(
        "rooms/<uuid:pk>/status-log/",
        views.RoomStatusLogView.as_view(),
        name="room-status-log",
    ),

    # ── Guests ────────────────────────────────────────────────────────────
    path("guests/",           views.GuestListCreateView.as_view(), name="guest-list"),
    path("guests/<uuid:pk>/", views.GuestDetailView.as_view(),     name="guest-detail"),

    # ── Extra services ────────────────────────────────────────────────────
    path("services/",           views.ExtraServiceListCreateView.as_view(), name="extra-service-list"),
    path("services/<uuid:pk>/", views.ExtraServiceDetailView.as_view(),     name="extra-service-detail"),

    # ── Stays & folio ─────────────────────────────────────────────────────
    path("stays/",                                  views.StayListCreateView.as_view(),    name="stay-list"),
    path("stays/<uuid:pk>/",                        views.StayDetailView.as_view(),        name="stay-detail"),
    path("stays/<uuid:pk>/guests/",                 views.StayAdditionalGuestView.as_view(), name="stay-guest-add"),
    path("stays/<uuid:pk>/guests/<uuid:gid>/",      views.StayAdditionalGuestDetailView.as_view(), name="stay-guest-remove"),
    path("stays/<uuid:pk>/folio/",                  views.StayFolioView.as_view(),         name="stay-folio"),
    path("stays/<uuid:pk>/shift-room/",             views.StayShiftRoomView.as_view(),     name="stay-shift-room"),
    path("stays/<uuid:pk>/add-room/",               views.StayAddRoomView.as_view(),       name="stay-add-room"),
    path("stays/<uuid:pk>/remove-room/",            views.StayRemoveRoomView.as_view(),    name="stay-remove-room"),
    path("stays/<uuid:pk>/extend/",                 views.StayExtendView.as_view(),        name="stay-extend"),
    path("stays/<uuid:pk>/charges/",                views.StayChargeCreateView.as_view(),  name="stay-charge-create"),
    path("stays/<uuid:pk>/charges/<uuid:cid>/",     views.StayChargeVoidView.as_view(),    name="stay-charge-void"),
    path("stays/<uuid:pk>/payments/",               views.StayPaymentCreateView.as_view(), name="stay-payment-create"),
    path("stays/<uuid:pk>/orders/",                 views.StayOrderListCreateView.as_view(), name="stay-order-list"),
    path("stays/<uuid:pk>/orders/<uuid:oid>/post/", views.StayOrderPostView.as_view(),       name="stay-order-post"),
    path("orders/<uuid:oid>/items/",                 views.RoomOrderItemsAddView.as_view(),    name="room-order-add-items"),
    path("orders/<uuid:oid>/post/",                  views.RoomOrderPostView.as_view(),        name="room-order-post"),
    path("stays/<uuid:pk>/checkout/",               views.StayCheckOutView.as_view(),        name="stay-checkout"),

    # ── Invoices ──────────────────────────────────────────────────────────
    path("invoices/",                  views.StayInvoiceListView.as_view(),    name="invoice-list"),
    path("invoices/<uuid:pk>/",        views.StayInvoiceDetailView.as_view(),  name="invoice-detail"),
    path("invoices/<uuid:pk>/receipt/", views.StayInvoiceReceiptView.as_view(), name="invoice-receipt"),
]
