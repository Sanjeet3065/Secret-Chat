"""URL routing for contacts, contact requests, consent invitations, blocks & reports."""

from django.urls import path

from apps.contacts.views import (
    BlockDeleteView,
    BlockListCreateView,
    ContactDetailView,
    ContactDiscoverySearchView,
    ContactListView,
    ContactRequestActionView,
    ContactRequestListCreateView,
    InvitationListCreateView,
    InvitationRedeemView,
    InvitationRevokeView,
    ReportCreateView,
)

urlpatterns = [
    path("contacts/", ContactListView.as_view(), name="api-contacts-list"),
    path("contacts/discover/", ContactDiscoverySearchView.as_view(), name="api-contacts-discover"),
    path("contacts/<uuid:contact_id>/", ContactDetailView.as_view(), name="api-contact-detail"),
    path(
        "contact-requests/",
        ContactRequestListCreateView.as_view(),
        name="api-contact-requests-list",
    ),
    path(
        "contact-requests/<uuid:request_id>/accept/",
        ContactRequestActionView.as_view(action_type="accept"),
        name="api-contact-request-accept",
    ),
    path(
        "contact-requests/<uuid:request_id>/reject/",
        ContactRequestActionView.as_view(action_type="reject"),
        name="api-contact-request-reject",
    ),
    path(
        "contact-requests/<uuid:request_id>/cancel/",
        ContactRequestActionView.as_view(action_type="cancel"),
        name="api-contact-request-cancel",
    ),
    path("invitations/", InvitationListCreateView.as_view(), name="api-invitations-list"),
    path("invitations/redeem/", InvitationRedeemView.as_view(), name="api-invitations-redeem"),
    path(
        "invitations/<uuid:invitation_id>/",
        InvitationRevokeView.as_view(),
        name="api-invitation-revoke",
    ),
    path("blocks/", BlockListCreateView.as_view(), name="api-blocks-list"),
    path("blocks/<uuid:block_id>/", BlockDeleteView.as_view(), name="api-block-delete"),
    path("reports/", ReportCreateView.as_view(), name="api-reports-create"),
]
