"""URL routing for Phase 05 1:1 messaging endpoints under /api/v1/."""

from django.urls import path

from apps.messaging.views import (
    ConversationDeliveredView,
    ConversationMessagesView,
    ConversationReadView,
    DirectConversationDetailView,
    DirectConversationListCreateView,
    DirectConversationPreferencesView,
    MessageDeleteView,
    MessageEditView,
    MessageForwardView,
    MessageReactionView,
)

urlpatterns = [
    path(
        "conversations/",
        DirectConversationListCreateView.as_view(),
        name="api-conversations-list",
    ),
    path(
        "conversations/<uuid:conversation_id>/",
        DirectConversationDetailView.as_view(),
        name="api-conversation-detail",
    ),
    path(
        "conversations/<uuid:conversation_id>/preferences/",
        DirectConversationPreferencesView.as_view(),
        name="api-conversation-preferences",
    ),
    path(
        "conversations/<uuid:conversation_id>/messages/",
        ConversationMessagesView.as_view(),
        name="api-conversation-messages",
    ),
    path(
        "conversations/<uuid:conversation_id>/delivered/",
        ConversationDeliveredView.as_view(),
        name="api-conversation-delivered",
    ),
    path(
        "conversations/<uuid:conversation_id>/read/",
        ConversationReadView.as_view(),
        name="api-conversation-read",
    ),
    path(
        "messages/<uuid:message_id>/",
        MessageEditView.as_view(),
        name="api-message-edit",
    ),
    path(
        "messages/<uuid:message_id>/delete/",
        MessageDeleteView.as_view(),
        name="api-message-delete",
    ),
    path(
        "messages/<uuid:message_id>/forward/",
        MessageForwardView.as_view(),
        name="api-message-forward",
    ),
    path(
        "messages/<uuid:message_id>/reactions/",
        MessageReactionView.as_view(),
        name="api-message-reactions",
    ),
]
