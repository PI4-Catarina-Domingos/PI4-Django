# Inventário PostgreSQL do PI4

**Fonte:** catálogo do PostgreSQL local pi4_dev, schema pi4, consultado em 2026-11-26 dentro de BEGIN TRANSACTION READ ONLY e terminado com ROLLBACK. Versão reportada pelo servidor: PostgreSQL 18.4. Os scripts PI4-Database/migrations/001_order_capture.sql e 002_auth_sessions.sql foram consultados para confronto, não executados.

## Relações e tabelas

| Tabela | Colunas (tipo PostgreSQL) | Chave primária | Chaves estrangeiras e cardinalidade |
| --- | --- | --- | --- |
| clinics | id uuid, name text | id | Uma clinic pode estar associada a zero ou muitas memberships e encomendas. |
| users | id uuid, email text, display_name text, password_hash text, active boolean, created_at timestamptz | id | Identidade usada por roles, memberships, permissões e sessões. |
| user_roles | user_id uuid, role_code text | user_id | user_id → users.id ON DELETE RESTRICT; no máximo uma role por user. |
| clinic_memberships | user_id uuid, clinic_id uuid | user_id | user_id → users.id e clinic_id → clinics.id, ambas ON DELETE RESTRICT; no máximo uma membership por user, uma clinic pode ter várias. |
| collaborator_permissions | user_id uuid, can_create_orders boolean, can_create_works boolean | user_id | user_id → users.id ON DELETE RESTRICT; no máximo uma linha de permissões por user. |
| auth_sessions | id uuid, user_id uuid, token_hash text, created_at timestamptz, expires_at timestamptz, revoked_at timestamptz nullable | id | user_id → users.id ON DELETE RESTRICT; um user pode ter várias sessões. |
| work_types | id uuid, name text, active boolean | id | Um tipo de trabalho pode ter várias etapas de catálogo e ser referenciado por vários trabalhos. |
| work_type_stages | id uuid, work_type_id uuid, position integer, name text | id | work_type_id → work_types.id; posições únicas por tipo. |
| orders | id uuid, clinic_id uuid nullable, doctor_name text, patient_name text, created_at timestamptz | id | clinic_id → clinics.id; opcional, sem ON DELETE explícito (comportamento PostgreSQL NO ACTION). Uma encomenda tem pelo menos um work por trigger diferido. |
| works | id uuid, order_id uuid, position integer, work_type_id uuid, type_name_snapshot text | id | order_id → orders.id, work_type_id → work_types.id; um work pertence a uma order e referencia um tipo. |
| work_stages | id uuid, work_id uuid, position integer, name_snapshot text | id | work_id → works.id; um work tem pelo menos uma etapa por trigger diferido. |
| schema_migrations | name text, sha256 text, applied_at timestamptz | name | Ledger técnico; sem FKs. |

Todos os UUIDs são fornecidos pela aplicação (o catálogo não apresenta default). Os campos created_at são timestamptz, com default now() excepto orders.created_at, cujo default é clock_timestamp(). O campo active em users e work_types tem default true; as duas permissões booleanas têm default false. As restantes colunas são NOT NULL, salvo orders.clinic_id e auth_sessions.revoked_at.

## Constraints

- PKs nas doze tabelas; FKs listadas na tabela acima.
- Unicidade: users.email, auth_sessions.token_hash, work_type_stages(work_type_id, position), works(order_id, position) e work_stages(work_id, position).
- user_roles.role_code aceita apenas ADMIN, COLLABORATOR ou CLINIC.
- Os nomes e snapshots têm checks de comprimento após btrim: 1–200 caracteres. users.display_name e orders.patient_name/doctor_name seguem essa regra. users.email tem de ser igual a lower(btrim(email)) e ter 3–254 caracteres.
- users.password_hash tem comprimento entre 40 e 512; auth_sessions.token_hash tem formato hexadecimal minúsculo de 64 caracteres.
- work_type_stages.position, works.position e work_stages.position têm de ser positivos.
- Sessões exigem expires_at > created_at; revoked_at é nulo ou >= created_at.
- Não há uma constraint simples que obrigue user_roles ou collaborator_permissions a existir para cada user. A política de associação de role/membership continua documentada como evolutiva nos comentários da migração.

## Índices

Além dos índices únicos implícitos nas PKs/uniqueness acima:

- clinic_memberships_clinic_id_idx em clinic_memberships(clinic_id).
- auth_sessions_user_active_idx em (user_id, expires_at) com predicado revoked_at IS NULL.
- orders_clinic_created_id em (clinic_id, created_at DESC, id DESC).
- orders_created_id em (created_at DESC, id DESC).

O catálogo devolveu 21 índices ao contar PKs e índices únicos.

## Funções, triggers, vistas e procedimentos

O schema tem quatro funções PL/pgSQL, todas com retorno trigger: ensure_order_has_works, ensure_work_has_stages, reject_snapshot_mutation, lock_stage_type. Não foram encontradas funções SQL invocáveis nem procedures.

Foram encontrados sete triggers:

| Trigger | Tabela/evento | Efeito descrito pelo código SQL |
| --- | --- | --- |
| order_requires_works | orders, após INSERT, constraint diferida | Exige pelo menos um work antes do commit. |
| preserve_order_works | works, após DELETE ou UPDATE, constraint diferida | Impede que a order existente fique sem works. |
| work_requires_stages | works, após INSERT, constraint diferida | Exige pelo menos uma etapa snapshot antes do commit. |
| preserve_work_stages | work_stages, após DELETE ou UPDATE, constraint diferida | Impede que um work existente fique sem etapas. |
| immutable_work_stages | work_stages, antes de UPDATE/DELETE | Rejeita alteração ou remoção de snapshots. |
| immutable_work_definition | works, antes de atualização de work_type_id, type_name_snapshot ou order_id | Rejeita alteração dos campos imutáveis do snapshot. |
| stage_type_lock | work_type_stages, antes de INSERT/UPDATE/DELETE | Bloqueia a linha do tipo durante mudanças de etapas. |

Não existem vistas nem procedures no schema pi4.

## Histórico SQL aplicado

O ledger pi4.schema_migrations contém:

| Nome | SHA-256 | applied_at |
| --- | --- | --- |
| 001_order_capture.sql | 233eb6a835e74db2fa83205e6200b7a6c9b702e1007d2b343e6c430328a5e275 | 2026-11-18 12:07:19.220+00 |
| 002_auth_sessions.sql | 535ab11784b938e2266f79bde19baa1019ec2e1ffd8ecbccc3d59287985712fc | 2026-11-18 12:07:19.220+00 |

Os nomes e hashes correspondem aos scripts disponíveis no repositório observado. A auditoria não executou nem alterou migrações.

## Colaboradores e médicos

- A conta está em users; o perfil base disponível é email, nome de apresentação, estado ativo e data de criação. A role fica em user_roles; a membership de clínica, se existir, em clinic_memberships; as capacidades atuais de colaborador em collaborator_permissions.
- Não há tabela de perfil de colaborador com dados de RH/contacto adicionais.
- O inventário original não continha tabelas de médicos. Os modelos Django e a API prepararam `doctors` e `doctor_clinics`, mas a existência física destas tabelas no destino deve ser confirmada antes da execução em produção.
- `orders.doctor_name` continua a ser texto obrigatório com check de tamanho e não deve ser presumido como chave persistida de médico.
- Não há dados de sessão Django, grupos/permissões Django ou tabelas de autenticação do Django. auth_sessions é a tabela própria da API Express.