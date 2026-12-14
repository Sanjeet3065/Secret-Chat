from django.urls import path

from apps.e2ee.views import (
    CallE2eeKeysView,
    ConversationE2eeClaimBundlesView,
    ConversationE2eeStatusView,
    ConversationE2eeVerifyView,
    E2eeDeviceApproveView,
    E2eeDeviceProvisionConsumeView,
    E2eeDeviceRegisterView,
    E2eeDeviceRevokeView,
    E2eeEncryptedBackupView,
    E2eeKeyPackagesUploadView,
    E2eeMlsCommitsView,
    E2eePendingWelcomesView,
    E2eeWelcomeAckView,
    GroupE2eeClaimBundlesView,
    GroupE2eeStatusView,
)

urlpatterns = [
    path("e2ee/devices/register/", E2eeDeviceRegisterView.as_view(), name="api-e2ee-dev-register"),
    path(
        "e2ee/devices/key-packages/",
        E2eeKeyPackagesUploadView.as_view(),
        name="api-e2ee-kp-upload",
    ),
    path(
        "e2ee/devices/<uuid:device_id>/approve/",
        E2eeDeviceApproveView.as_view(),
        name="api-e2ee-dev-approve",
    ),
    path(
        "e2ee/devices/<uuid:device_id>/provision/",
        E2eeDeviceProvisionConsumeView.as_view(),
        name="api-e2ee-dev-provision",
    ),
    path(
        "e2ee/devices/<uuid:device_id>/revoke/",
        E2eeDeviceRevokeView.as_view(),
        name="api-e2ee-dev-revoke",
    ),
    path(
        "e2ee/conversations/<uuid:conversation_id>/status/",
        ConversationE2eeStatusView.as_view(),
        name="api-e2ee-conv-status",
    ),
    path(
        "e2ee/conversations/<uuid:conversation_id>/bundles/claim/",
        ConversationE2eeClaimBundlesView.as_view(),
        name="api-e2ee-conv-claim",
    ),
    path(
        "e2ee/conversations/<uuid:conversation_id>/verify/",
        ConversationE2eeVerifyView.as_view(),
        name="api-e2ee-conv-verify",
    ),
    path(
        "e2ee/groups/<uuid:group_id>/status/",
        GroupE2eeStatusView.as_view(),
        name="api-e2ee-grp-status",
    ),
    path(
        "e2ee/groups/<uuid:group_id>/bundles/claim/",
        GroupE2eeClaimBundlesView.as_view(),
        name="api-e2ee-grp-claim",
    ),
    path("e2ee/commits/", E2eeMlsCommitsView.as_view(), name="api-e2ee-commits"),
    path(
        "e2ee/welcomes/pending/",
        E2eePendingWelcomesView.as_view(),
        name="api-e2ee-welcomes-pending",
    ),
    path(
        "e2ee/welcomes/<uuid:welcome_id>/ack/",
        E2eeWelcomeAckView.as_view(),
        name="api-e2ee-welcome-ack",
    ),
    path("e2ee/backup/", E2eeEncryptedBackupView.as_view(), name="api-e2ee-backup"),
    path("calls/<uuid:call_id>/e2ee-keys/", CallE2eeKeysView.as_view(), name="api-call-e2ee-keys"),
]
