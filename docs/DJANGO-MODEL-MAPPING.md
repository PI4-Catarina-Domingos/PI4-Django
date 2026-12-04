# Correspondência Django ↔ PostgreSQL

Os modelos são projeções não geridas: todos declaram managed = False; o search_path da ligação é definido como pi4,public. Nenhuma migração Django foi criada ou executada.

| App Django | Modelo | Tabela pi4 | Chave/relacionamentos |
| --- | --- | --- | --- |
| core | SchemaMigration | schema_migrations | name PK; sha256, applied_at. |
| clinics | Clinic | clinics | UUID id PK. |
| accounts | PI4User | users | UUID id PK; email unique. |
| accounts | UserRole | user_roles | user one-to-one/PK → PI4User. |
| accounts | ClinicMembership | clinic_memberships | user one-to-one/PK → PI4User; clinic FK → Clinic. |
| accounts | AuthSession | auth_sessions | UUID id PK; user FK → PI4User; token hash unique. |
| catalog | WorkType | work_types | UUID id PK. |
| catalog | WorkTypeStage | work_type_stages | UUID id PK; work_type FK; unique (work_type, position). |
| orders | Order | orders | UUID id PK; nullable clinic FK → Clinic. doctor_name permanece texto. |
| orders | Work | works | UUID id PK; order e work_type FKs; unique (order, position). |
| orders | WorkStage | work_stages | UUID id PK; work FK; unique (work, position). |
| collaborators | CollaboratorPermission | collaborator_permissions | user one-to-one/PK → PI4User. |
| doctors | Doctor | doctors | UUID id PK; dados profissionais e estado ativo. |
| doctors | DoctorClinic | doctor_clinics | Associação muitos-para-muitos entre médicos e clínicas, com estado ativo. |

As FKs existentes usam on_delete=DO_NOTHING na camada Django para não simular cascatas. O PostgreSQL continua responsável por ON DELETE RESTRICT/NO ACTION conforme o catálogo.

## Diferenças intencionais

- Os defaults e todos os CHECK constraints ficam documentados em DATABASE-MAPPING.md; esta fase não duplica validação de dados no Python e não oferece operações de escrita.
- Os triggers não têm equivalente nos modelos: são regras PostgreSQL observadas e permanecem fonte de verdade.
- Índices e unicidades relevantes foram descritos em Meta quando representáveis; os modelos unmanaged não criam esses objetos. O índice clinic_memberships_clinic_id_idx permanece documentado em DATABASE-MAPPING.md, mas foi omitido de Meta porque o nome real excede o limite de 30 caracteres validado pelo Django.
- PI4User é apenas um modelo de tabela. Não é AUTH_USER_MODEL, não ativa django.contrib.auth e não traduz a autenticação Express.
- O schema é escolhido na ligação por PI4_DB_SCHEMA e search_path; os nomes de tabela permanecem iguais aos reais.
- AuthSession mapeia a sessão Express existente apenas para leitura futura. Não há autenticação Django implementada.

## Colaboradores e médicos

Não foi criada uma entidade Collaborator separada: os dados comuns vivem em users, a role em user_roles, a associação opcional a clínica em clinic_memberships e as duas flags de capacidade em collaborator_permissions. O schema não contém outros campos de perfil.

Os modelos `Doctor` e `DoctorClinic` são projeções preparadas para a API clínica e administrativa. O inventário original não continha estas entidades; a existência física das tabelas `doctors` e `doctor_clinics` deve ser confirmada no destino antes de usar estas rotas em produção. Nenhuma migration Django foi criada por esta aplicação e o Django não executa DDL.
