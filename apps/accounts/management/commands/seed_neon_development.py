import getpass
import uuid

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone

from apps.accounts.auth_service import hash_legacy_password, verify_stored_password
from apps.accounts.models import ClinicMembership, PI4User, UserRole
from apps.clinics.models import Clinic
from apps.collaborators.models import CollaboratorPermission


PROJECT_ID = "withered-term-06684353"
BRANCH_ID = "br-icy-hall-bjuudymk"
CLINIC_ID = uuid.uuid5(uuid.NAMESPACE_URL, "pi4/development/clinic-test")
CLINIC_NAME = "Clínica TESTE PI4 Neon"
ACCOUNTS = (
    ("teste@gmail.com", "Administrador Teste", "ADMIN"),
    ("colaborador.teste@example.com", "Colaborador Teste", "COLLABORATOR"),
    ("clinica.teste@example.com", "Clínica Teste", "CLINIC"),
)


class Command(BaseCommand):
    help = "Cria ou valida as contas sintéticas autorizadas na Neon development."

    def add_arguments(self, parser):
        parser.add_argument("--confirm-branch", required=True)

    def handle(self, *args, **options):
        if (
            settings.PI4_DB_TARGET != "neon"
            or settings.PI4_NEON_BRANCH_ID != BRANCH_ID
            or options["confirm_branch"] != BRANCH_ID
        ):
            raise CommandError("O seed só pode executar na branch Neon development autorizada.")
        password = getpass.getpass("Palavra-passe comum das contas sintéticas: ")
        if not password:
            raise CommandError("A palavra-passe é obrigatória.")

        created = []
        verified = []
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                """SELECT current_database(), current_schema(),
                current_setting('neon.project_id', true),
                current_setting('neon.branch_id', true)"""
            )
            if cursor.fetchone() != ("neondb", "pi4", PROJECT_ID, BRANCH_ID):
                raise CommandError("A ligação não corresponde à branch development autorizada.")
            cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [412026, 18])

            clinics = list(Clinic.objects.filter(name=CLINIC_NAME).order_by("id"))
            if clinics and [item.id for item in clinics] != [CLINIC_ID]:
                raise CommandError("Existe uma clínica de teste incompatível.")
            clinic, _ = Clinic.objects.get_or_create(
                id=CLINIC_ID, defaults={"name": CLINIC_NAME}
            )
            if clinic.name != CLINIC_NAME:
                raise CommandError("O identificador da clínica de teste está ocupado.")

            for email, display_name, role in ACCOUNTS:
                user = PI4User.objects.filter(email=email).first()
                if user is None:
                    user = PI4User.objects.create(
                        id=uuid.uuid4(),
                        email=email,
                        display_name=display_name,
                        password_hash=hash_legacy_password(password),
                        active=True,
                        created_at=timezone.now(),
                    )
                    UserRole.objects.create(user=user, role_code=role)
                    if role == "COLLABORATOR":
                        CollaboratorPermission.objects.create(
                            user=user,
                            can_create_orders=False,
                            can_create_works=False,
                        )
                    elif role == "CLINIC":
                        ClinicMembership.objects.create(user=user, clinic=clinic)
                    created.append(role)
                else:
                    self._validate_existing(user, display_name, role, clinic, password)
                    verified.append(role)

        self.stdout.write(
            self.style.SUCCESS(
                f"Seed concluído. Criados: {len(created)}. Validados: {len(verified)}."
            )
        )

    def _validate_existing(self, user, display_name, role, clinic, password):
        valid = (
            user.active
            and user.display_name == display_name
            and verify_stored_password(password, user.password_hash)
            and UserRole.objects.filter(user=user, role_code=role).exists()
        )
        membership = ClinicMembership.objects.filter(user=user)
        permissions = CollaboratorPermission.objects.filter(user=user)
        if role == "CLINIC":
            valid = valid and membership.filter(clinic=clinic).exists() and not permissions.exists()
        elif role == "COLLABORATOR":
            valid = (
                valid
                and not membership.exists()
                and permissions.filter(
                    can_create_orders=False, can_create_works=False
                ).exists()
            )
        else:
            valid = valid and not membership.exists() and not permissions.exists()
        if not valid:
            raise CommandError(f"A conta existente para {role} é incompatível.")
