"""URL routing for Phase 08/09 individual & group audio calling endpoints + webhook."""

from django.urls import path

from apps.calls.views import (
    AudioCallAcceptView,
    AudioCallActiveView,
    AudioCallCancelView,
    AudioCallConnectionStateView,
    AudioCallDetailView,
    AudioCallEndView,
    AudioCallHistoryView,
    AudioCallInitiateView,
    AudioCallRejectView,
    AudioCallTokenView,
    GroupCallActiveView,
    GroupCallConnectionView,
    GroupCallDeclineView,
    GroupCallEndView,
    GroupCallHistoryView,
    GroupCallInitiateView,
    GroupCallJoinView,
    GroupCallLeaveView,
    GroupCallTokenView,
    LiveKitWebhookView,
)

urlpatterns = [
    path("calls/", AudioCallInitiateView.as_view(), name="api-calls-initiate"),
    path("calls/active/", AudioCallActiveView.as_view(), name="api-calls-active"),
    path("calls/history/", AudioCallHistoryView.as_view(), name="api-calls-history"),
    path("calls/<uuid:call_id>/", AudioCallDetailView.as_view(), name="api-calls-detail"),
    path("calls/<uuid:call_id>/accept/", AudioCallAcceptView.as_view(), name="api-calls-accept"),
    path("calls/<uuid:call_id>/reject/", AudioCallRejectView.as_view(), name="api-calls-reject"),
    path("calls/<uuid:call_id>/cancel/", AudioCallCancelView.as_view(), name="api-calls-cancel"),
    path("calls/<uuid:call_id>/end/", AudioCallEndView.as_view(), name="api-calls-end"),
    path("calls/<uuid:call_id>/token/", AudioCallTokenView.as_view(), name="api-calls-token"),
    path(
        "calls/<uuid:call_id>/connection/",
        AudioCallConnectionStateView.as_view(),
        name="api-calls-connection",
    ),
    path(
        "groups/<uuid:group_id>/calls/",
        GroupCallInitiateView.as_view(),
        name="api-group-calls-initiate",
    ),
    path(
        "groups/<uuid:group_id>/calls/active/",
        GroupCallActiveView.as_view(),
        name="api-group-calls-active",
    ),
    path(
        "groups/<uuid:group_id>/calls/history/",
        GroupCallHistoryView.as_view(),
        name="api-group-calls-history",
    ),
    path(
        "groups/<uuid:group_id>/calls/<uuid:call_id>/join/",
        GroupCallJoinView.as_view(),
        name="api-group-calls-join",
    ),
    path(
        "groups/<uuid:group_id>/calls/<uuid:call_id>/decline/",
        GroupCallDeclineView.as_view(),
        name="api-group-calls-decline",
    ),
    path(
        "groups/<uuid:group_id>/calls/<uuid:call_id>/leave/",
        GroupCallLeaveView.as_view(),
        name="api-group-calls-leave",
    ),
    path(
        "groups/<uuid:group_id>/calls/<uuid:call_id>/end/",
        GroupCallEndView.as_view(),
        name="api-group-calls-end",
    ),
    path(
        "groups/<uuid:group_id>/calls/<uuid:call_id>/token/",
        GroupCallTokenView.as_view(),
        name="api-group-calls-token",
    ),
    path(
        "groups/<uuid:group_id>/calls/<uuid:call_id>/connection/",
        GroupCallConnectionView.as_view(),
        name="api-group-calls-connection",
    ),
    path("webhooks/livekit/", LiveKitWebhookView.as_view(), name="api-webhooks-livekit"),
]
