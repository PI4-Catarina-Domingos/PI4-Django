from django.urls import path

from .health import health
from .auth import csrf_token, login, current_session, logout
from .mobile_auth import mobile_login, mobile_logout, mobile_session
from .admin_users import user_detail, user_password, user_sessions, users
from .admin_collaborators import collaborator_detail, collaborators
from .admin_doctors import doctor_detail, doctors
from .collaboration import (
    download_work_document,
    mark_all_notifications_read,
    mark_notification_read,
    notifications,
    work_documents,
    work_notes,
)
from .production import (
    execution_command,
    production_capabilities,
    production_works,
    work_events,
    work_executions,
    work_snapshot,
    work_stage_snapshots,
)
from .clinic_profile import (
    clinic_doctor_detail,
    clinic_doctors,
    clinic_odontogram,
    clinic_patient_detail,
    clinic_patients,
)

from . import directory, odontogram, operations, orders, site, site_media
from .clinics import (
    clinic_item,
    clinic_orders,
    clinic_reports,
    clinics_collection,
)

from .mobile_sync import synchronize, receipt

from .account import password

urlpatterns = [
    path("v1/auth/password/request", password, {"action": "request"}),
    path("v1/auth/password/reset", password, {"action": "reset"}),
    path("v1/auth/password/sessions", password, {"action": "sessions"}),
    path("v1/auth/password/change", password, {"action": "change"}),
    path("v1/admin/site", site.editor),
    path("v1/admin/site/revisions/<int:version>", site.revision),
    path("v1/admin/site/media", site_media.upload),
    path("v1/admin/site/media/<uuid:pk>", site_media.preview),
    path("v1/public/site", site.public_site),
    path("v1/public/media/<uuid:pk>", site_media.public_media),
    path("v1/mobile/sync", synchronize),
    path("v1/mobile/receipts/<uuid:key>", receipt),
    path("v1/auth/clinics/<uuid:pk>", directory.clinic_identity),
    path("v1/auth/mobile/clinics/<uuid:pk>", directory.clinic_identity, {"mobile": True}),
    path("v1/clinic/doctors", directory.clinic_doctors),
    path("v1/clinics", clinics_collection, name="api-clinics"),
    path("v1/clinics/reports", clinic_reports, name="api-clinic-reports"),
    path("v1/clinics/<uuid:clinic_id>", clinic_item, name="api-clinic-detail"),
    path("v1/clinics/<uuid:clinic_id>/orders", clinic_orders, name="api-clinic-orders"),
    path("v1/operations/capabilities", operations.capabilities),
    path("v1/odontogram/capabilities", odontogram.capabilities),
    path("v1/tooth-definitions", odontogram.tooth_definitions),
    path("v1/admin/eligibilities", operations.eligibilities),
    path("v1/admin/eligibilities/<uuid:pk>", operations.eligibility),
    path("v1/patient-records", operations.records),
    path("v1/patient-records/<uuid:pk>", operations.record_detail),
    path("v1/patient-records/<uuid:pk>/odontogram", odontogram.patient_odontogram),
    path("v1/patients", directory.patients),
    path("v1/patients/<uuid:pk>", directory.patients),
    path("v1/orders", orders.orders),
    path("v1/orders/<uuid:pk>", orders.order),
    path("v1/orders/<uuid:pk>/works", orders.add_work),
    path("v1/orders/<uuid:pk>/status", orders.status),
    path("v1/work-types", orders.work_types),
    path("v1/work-types/<uuid:pk>", orders.work_type),
    path("v1/admin/works", orders.works),
    path("v1/dashboard", directory.dashboard),
    path("v1/admin/audit", directory.events),
    path("v1/admin/audit/<uuid:pk>", directory.events),
    path("health", health, name="api-health"),
    path("v1/auth/csrf", csrf_token, name="api-auth-csrf"),
    path("v1/auth/login", login, name="api-auth-login"),
    path("v1/auth/session", current_session, name="api-auth-session"),
    path("v1/auth/logout", logout, name="api-auth-logout"),
    path("v1/auth/mobile/login", mobile_login, name="api-mobile-login"),
    path("v1/auth/mobile/session", mobile_session, name="api-mobile-session"),
    path("v1/auth/mobile/logout", mobile_logout, name="api-mobile-logout"),
    path("v1/works/capabilities", production_capabilities, name="api-production-capabilities"),
    path("v1/works", production_works, name="api-production-works"),
    path("v1/works/<uuid:work_id>", work_snapshot, name="api-work-snapshot"),
    path("v1/works/<uuid:work_id>/stages", work_stage_snapshots, name="api-work-stage-snapshots"),
    path("v1/works/<uuid:work_id>/odontogram", odontogram.work_odontogram, name="api-work-odontogram"),
    path("v1/works/<uuid:work_id>/executions", work_executions, name="api-work-executions"),
    path("v1/works/<uuid:work_id>/events", work_events, name="api-work-events"),
    path("v1/works/<uuid:work_id>/notes", work_notes, name="api-work-notes"),
    path("v1/works/<uuid:work_id>/documents", work_documents, name="api-work-documents"),
    path(
        "v1/works/<uuid:work_id>/documents/<uuid:document_id>",
        download_work_document,
        name="api-work-document-download",
    ),
    path("v1/notifications", notifications, name="api-notifications"),
    path(
        "v1/notifications/read-all",
        mark_all_notifications_read,
        name="api-notifications-read-all",
    ),
    path(
        "v1/notifications/<uuid:notification_id>/read",
        mark_notification_read,
        name="api-notification-read",
    ),
    path(
        "v1/works/<uuid:work_id>/execution-commands",
        execution_command,
        name="api-work-execution-commands",
    ),
    path("v1/admin/users", users, name="api-admin-users"),
    path("v1/admin/users/<uuid:user_id>", user_detail, name="api-admin-user-detail"),
    path("v1/admin/users/<uuid:user_id>/password", user_password, name="api-admin-user-password"),
    path("v1/admin/users/<uuid:user_id>/sessions/revoke", user_sessions, name="api-admin-user-sessions"),
    path("v1/admin/collaborators", collaborators, name="api-admin-collaborators"),
    path(
        "v1/admin/collaborators/<uuid:collaborator_id>",
        collaborator_detail,
        name="api-admin-collaborator-detail",
    ),
    path("v1/admin/doctors", doctors, name="api-admin-doctors"),
    path("v1/admin/doctors/<uuid:doctor_id>", doctor_detail, name="api-admin-doctor-detail"),
    path("v1/mobile/clinic/doctors", clinic_doctors, name="api-clinic-doctors"),
    path(
        "v1/mobile/clinic/doctors/<uuid:doctor_id>",
        clinic_doctor_detail,
        name="api-clinic-doctor-detail",
    ),
    path("v1/mobile/clinic/patients", clinic_patients, name="api-clinic-patients"),
    path(
        "v1/mobile/clinic/patients/<uuid:patient_id>",
        clinic_patient_detail,
        name="api-clinic-patient-detail",
    ),
    path(
        "v1/mobile/clinic/odontogram",
        clinic_odontogram,
        name="api-clinic-odontogram",
    ),

]
