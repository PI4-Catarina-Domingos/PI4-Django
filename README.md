# PI4-Django

Projeto Django + Django REST Framework para a integração incremental com o PI4. Nesta fase inclui apenas a configuração PostgreSQL, modelos não geridos que mapeiam o schema existente e o endpoint GET /api/health.

## Requisitos e instalação

Usar Python 3.14. A partir desta pasta, no PowerShell:

~~~powershell
py -3.14 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
~~~

Editar .env com as credenciais locais da base pi4_dev. O ficheiro .env é ignorado pelo Git; não colocar credenciais em código, documentação ou commits. As variáveis também podem ser definidas diretamente no ambiente do processo.

## Configuração PostgreSQL

O destino é selecionado por `PI4_DB_TARGET`.

| Destino | Configuração |
| --- | --- |
| `local` | Por omissão. `PI4_DB_NAME`, `PI4_DB_USER`, `PI4_DB_PASSWORD`, `PI4_DB_HOST` e `PI4_DB_PORT`. Exige loopback e uma base `pi4_`. |
| `neon` | `NEON_RUNTIME_DATABASE_URL` com a ligação **direta** do role `pi4_runtime_development` a `neondb`, `PI4_NEON_BRANCH_ID=br-icy-hall-bjuudymk` e `PI4_DB_SCHEMA=pi4`. Liga com `verify-full` e `channel_binding=require`. Se o libpq não encontrar raízes no sistema, apontar `PI4_NEON_CA_FILE` para um bundle PEM de CAs de confiança. |
| `test` | SQLite em memória. `manage.py test` seleciona-o mesmo que o ambiente do terminal esteja em Neon. O runner recusa configurar PostgreSQL para a suite. |
| Produção futura | Destino reservado até aprovação da infraestrutura e de credenciais de runtime com privilégios mínimos. |

O modo Neon é só de leitura por omissão. Usar `PI4_NEON_READ_ONLY=false` apenas na branch de desenvolvimento confirmada para operações de escrita, incluindo login e logout. Cada ligação valida a base, o schema, o ID da branch e o role antes das consultas da aplicação. A credencial owner é exclusiva da administração SQL e das migrations.

Na Neon o Django usa `search_path=pg_catalog,pi4,pg_temp`. A auditoria administrativa é obrigatória nesse destino. Em ambiente local, ativar `PI4_ADMIN_AUDIT_ENABLED=true` depois de instalar a migration 005. Cada evento guarda apenas o ator, entidade, operação e nomes de campos na mesma transação da mutação. Uma falha de persistência do evento reverte a operação. O Django não executa DDL.

O seed autorizado da Neon development pede a palavra-passe por entrada oculta e valida o projeto e a branch no servidor. A clínica sintética deve existir previamente, pois o runtime só tem leitura sobre clínicas. O seed recusa contas existentes incompatíveis.

~~~powershell
.\.venv\Scripts\python.exe manage.py seed_neon_development --confirm-branch br-icy-hall-bjuudymk
~~~

## Administração de utilizadores

As rotas administrativas exigem uma sessão Web `ADMIN`. As mutações mantêm CSRF ativo e revogam sessões após alterações de segurança.

| Método | Rota | Operação |
| --- | --- | --- |
| `GET`, `POST` | `/api/v1/admin/users` | Listar, pesquisar, filtrar e criar contas |
| `GET`, `PATCH` | `/api/v1/admin/users/{id}` | Consultar e editar identidade, role, permissões, membership e estado |
| `POST` | `/api/v1/admin/users/{id}/password` | Redefinir palavra-passe e revogar sessões |
| `POST` | `/api/v1/admin/users/{id}/sessions/revoke` | Revogar todas as sessões ativas |

Não existe endpoint `DELETE`. A desativação é lógica e o último administrador ativo fica protegido por bloqueio transacional das linhas relevantes.

Os modelos em apps/ têm managed = False. Não executar migrate nem makemigrations nesta fase.

## Executar e verificar

~~~powershell
.\.venv\Scripts\python.exe manage.py check
.\.venv\Scripts\python.exe manage.py test
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000
~~~

Noutro terminal:

~~~powershell
Invoke-RestMethod http://127.0.0.1:8000/api/health
~~~

Resposta esperada quando a ligação PostgreSQL funciona:

~~~json
{"status":"ok","database":"up"}
~~~

O endpoint executa apenas SELECT 1; se a base estiver indisponível, responde HTTP 503. Não existe ainda autenticação, CRUD, serializers de domínio ou regras de negócio.

## Organização

- config/: definições Django, configuração da ligação, URLs, ASGI e WSGI.
- apps/accounts/: users, roles, memberships e sessões existentes.
- apps/clinics/: clínicas.
- apps/catalog/: tipos de trabalho e etapas de catálogo.
- apps/orders/: encomendas, trabalhos e snapshots de etapas.
- apps/collaborators/: tabela existente de permissões de colaborador.
- apps/doctors/: módulo preparado, sem modelo porque o schema não contém entidade de médicos.
- apps/core/: registo de migrações SQL já aplicado.
- api/v1/: endpoint inicial de saúde.
- docs/: inventário, ERD e correspondência de tabelas/modelos.

## Perfil móvel da clínica

As sessões móveis também podem autenticar utilizadores com perfil `CLINIC`.

| Método | Rota | Operação |
|---|---|---|
| `GET` | `/api/v1/mobile/clinic/doctors?q=...` | Listar e pesquisar médicos associados à clínica |
| `GET` | `/api/v1/mobile/clinic/doctors/{id}` | Consultar um médico associado à clínica |
| `GET` | `/api/v1/mobile/clinic/patients?q=...` | Projetar pacientes únicos existentes em encomendas da clínica |
| `GET` | `/api/v1/mobile/clinic/patients/{id}` | Consultar a projeção e os últimos dados disponíveis em encomendas |
| `GET` | `/api/v1/mobile/clinic/odontogram` | Reportar `501 NOT_CONFIGURED` enquanto não existir entidade persistida |

Todas estas rotas usam Bearer móvel e mantêm o âmbito à clínica da sessão. Pacientes e odontograma não têm tabelas no schema atual: a lista de pacientes é derivada de `orders.patient_name` e não cria perfis nem dados demonstrativos. Escrita de pacientes e persistência de odontograma dependem de migrations aprovadas.

O mapeamento foi confirmado em leitura direta da base local e está detalhado em docs/DATABASE-MAPPING.md. Os modelos não são um substituto do repositório de migrações SQL, que continua a ser a fonte das alterações ao schema.
