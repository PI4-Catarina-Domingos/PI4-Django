# ERD observado — schema pi4

O diagrama reflete as PKs/FKs e os triggers diferidos observados na base local. As relações opcionais não devem ser interpretadas como requisitos adicionais.

~~~mermaid
erDiagram
    CLINICS ||--o{ CLINIC_MEMBERSHIPS : has
    USERS ||--o| USER_ROLES : assigned
    USERS ||--o| CLINIC_MEMBERSHIPS : belongs
    USERS ||--o| COLLABORATOR_PERMISSIONS : configured
    USERS ||--o{ AUTH_SESSIONS : opens
    CLINICS ||--o{ ORDERS : receives
    ORDERS ||--|{ WORKS : contains
    WORK_TYPES ||--o{ WORK_TYPE_STAGES : defines
    WORK_TYPES ||--o{ WORKS : classifies
    WORKS ||--|{ WORK_STAGES : snapshots

    CLINICS {
        uuid id PK
        text name
    }
    USERS {
        uuid id PK
        text email UK
        text display_name
        text password_hash
        boolean active
        timestamptz created_at
    }
    USER_ROLES {
        uuid user_id PK, FK
        text role_code
    }
    CLINIC_MEMBERSHIPS {
        uuid user_id PK, FK
        uuid clinic_id FK
    }
    COLLABORATOR_PERMISSIONS {
        uuid user_id PK, FK
        boolean can_create_orders
        boolean can_create_works
    }
    AUTH_SESSIONS {
        uuid id PK
        uuid user_id FK
        text token_hash UK
        timestamptz created_at
        timestamptz expires_at
        timestamptz revoked_at
    }
    ORDERS {
        uuid id PK
        uuid clinic_id FK
        text doctor_name
        text patient_name
        timestamptz created_at
    }
    WORKS {
        uuid id PK
        uuid order_id FK
        integer position
        uuid work_type_id FK
        text type_name_snapshot
    }
    WORK_TYPES {
        uuid id PK
        text name
        boolean active
    }
    WORK_TYPE_STAGES {
        uuid id PK
        uuid work_type_id FK
        integer position
        text name
    }
    WORK_STAGES {
        uuid id PK
        uuid work_id FK
        integer position
        text name_snapshot
    }
    SCHEMA_MIGRATIONS {
        text name PK
        text sha256
        timestamptz applied_at
    }
~~~

orders.clinic_id é anulável. A relação CLINICS ||--o{ ORDERS representa que uma clínica pode ter zero/muitas encomendas e que cada encomenda pode não ter clínica. Os triggers diferidos obrigam cada encomenda existente a ter um ou mais works e cada work existente a ter uma ou mais etapas.

Não existe tabela de médicos. ORDERS.doctor_name continua texto; não há relação desenhada com uma entidade DOCTORS. A relação de clínica com colaboradores é indireta, através de users → clinic_memberships → clinics.

## Extensão 014 — Pacientes e Odontograma FDI

A migration `014_patient_details_odontogram.sql` estende `pi4.patients` e adiciona as tabelas relacionais de odontograma:

~~~mermaid
erDiagram
    CLINICS ||--o{ PATIENTS : owns
    PATIENTS ||--o{ PATIENT_ODONTOGRAM : charts
    TOOTH_DEFINITIONS ||--o{ PATIENT_ODONTOGRAM : identifies
    WORKS ||--o{ WORK_TEETH : targets
    TOOTH_DEFINITIONS ||--o{ WORK_TEETH : classifies
    USERS ||--o{ PATIENT_ODONTOGRAM : updates

    PATIENTS {
        uuid id PK
        uuid clinic_id FK
        text name
        text gender
        integer age
        date birth_date
        text phone
        text email
        text nif
        text notes
        boolean active
        integer revision
        timestamptz created_at
        timestamptz updated_at
    }
    TOOTH_DEFINITIONS {
        smallint fdi_code PK
        text dentition
        text arch
        smallint quadrant
        smallint position
    }
    PATIENT_ODONTOGRAM {
        uuid patient_id PK, FK
        smallint fdi_code PK, FK
        text status
        text notes
        uuid updated_by_user_id FK
        timestamptz created_at
        timestamptz updated_at
    }
    WORK_TEETH {
        uuid work_id PK, FK
        smallint fdi_code PK, FK
        text notes
        timestamptz created_at
    }
~~~