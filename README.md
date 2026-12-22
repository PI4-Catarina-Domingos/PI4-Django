# PI4-Django

Projeto Django + Django REST Framework para a API PI4, incluindo autenticação, utilizadores, colaboradores, médicos, autenticação móvel e health. Os modelos PostgreSQL são não geridos; as alterações estruturais são versionadas e executadas em PI4-Database.

## Requisitos e instalação

Usar Python 3.14. A partir desta pasta, no PowerShell:

~~~powershell
py -3.14 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
~~~

O `.env.example` seleciona a Neon development partilhada pela equipa. Copiar o ficheiro para `.env` e preencher `NEON_RUNTIME_DATABASE_URL` apenas quando o role runtime estiver provisionado. O `.env` é ignorado pelo Git; nunca colocar credenciais em código, documentação, commits ou no chat. Cada pessoa guarda a sua configuração localmente.

## Configuração PostgreSQL

O destino é selecionado por `PI4_DB_TARGET`.

| Destino | Configuração |
| --- | --- |
| `neon` | Destino recomendado para a equipa. `NEON_RUNTIME_DATABASE_URL` deve ser a ligação **direta, sem pooler**, do role `pi4_runtime_development` a `neondb`, com `PI4_NEON_BRANCH_ID=br-icy-hall-bjuudymk` e `PI4_DB_SCHEMA=pi4`. O Django força `verify-full` e `channel_binding=require`; nunca usar `neondb_owner` como role da aplicação. Por omissão o Django usa as raízes PEM do pacote certifi instalado no ambiente virtual. |
| `local` | Alternativa explícita. Definir `PI4_DB_TARGET=local` e configurar `PI4_DB_NAME`, `PI4_DB_USER`, `PI4_DB_PASSWORD`, `PI4_DB_HOST` e `PI4_DB_PORT`. Exige loopback e uma base `pi4_`. |
| `test` | SQLite em memória. `manage.py test` seleciona-o mesmo que o ambiente do terminal esteja em Neon. O runner recusa configurar PostgreSQL para a suite. |
| Produção futura | Destino reservado até aprovação da infraestrutura e de credenciais de runtime com privilégios mínimos. |

O role runtime de development já tem privilégios mínimos aprovados para as operações da aplicação. `PI4_NEON_READ_ONLY=false` permite as escritas previstas; usar `true` apenas para sessões de inspeção sem alterações (login/logout também escrevem sessões). Cada ligação valida a base, o schema, o ID da branch e o role antes das consultas da aplicação. A credencial owner é exclusiva da administração SQL e das migrations.

Na Neon o Django usa `search_path=pg_catalog,pi4,pg_temp`. A auditoria administrativa é obrigatória nesse destino. Cada evento guarda apenas o ator, entidade, operação e nomes de campos na mesma transação da mutação. Uma falha de persistência do evento reverte a operação. O Django não executa DDL.

### Configuração partilhada da equipa

Usar este bloco em cada computador de Ana Costa, Ana Caló, Dinis e João Silva, dentro do `.env` local. Obter o URI e a password através do gestor de segredos aprovado pela equipa ou do responsável pela Neon; não os enviar por chat. No painel Neon, selecionar o projeto `pi4_dev`, branch `development`, base `neondb`, role `pi4_runtime_development` e ligação **Direct** (não pooled). Codificar caracteres reservados da password como percent-encoding no URI.

~~~dotenv
PI4_DB_TARGET=neon
PI4_DB_SCHEMA=pi4
PI4_NEON_BRANCH_ID=br-icy-hall-bjuudymk
PI4_NEON_READ_ONLY=false
NEON_RUNTIME_DATABASE_URL=postgresql://pi4_runtime_development:<PASSWORD_CODIFICADA>@<HOST_DIRECTO_NEON>:5432/neondb?sslmode=verify-full&channel_binding=require
PI4_NEON_CA_FILE=<CAMINHO_LOCAL_OPCIONAL_PARA_BUNDLE_PEM>
~~~

O role runtime foi provisionado na Neon development com `LOGIN`, sem herança, ownership, DDL, privilégios sobre sequences ou mutação do audit log. Obter a credencial através do gestor de segredos aprovado pela equipa; não a enviar por chat. A variável opcional `PI4_NEON_CA_FILE` permite indicar outro ficheiro PEM persistente de confiança. Evitar caminhos temporários. Para confirmar o caminho predefinido, executar `python -m certifi` no ambiente virtual.

O PostgreSQL local continua disponível selecionando `PI4_DB_TARGET=local` e preenchendo as variáveis locais no `.env`. A aplicação não alterna silenciosamente entre destinos.

### Estado de provisionamento Neon

Em 22/12/2026, a branch development `br-icy-hall-bjuudymk` de `pi4_dev` ficou com as migrations 001–013 em `neondb.pi4` e o workflow ativo. O Django não aplica migrações ao arrancar. A permissão de execução é gerida no repositório PI4-Database por `scripts/op01-workflow.sql`. A opção `PI4_OPERATIONAL_WORKFLOW_ENABLED=false` bloqueia os comandos nesse processo mesmo com a permissão concedida. Confirmar a disponibilidade em `GET /api/v1/operations/capabilities` com sessão administrativa. A elegibilidade de cada colaborador é independente. Consultar o [contrato da API](docs/API-V1.md) para as rotas e os ensaios isolados.

O seed autorizado da Neon development pede a palavra-passe por entrada oculta e valida o projeto e a branch no servidor. A clínica sintética deve existir previamente. O seed recusa contas existentes incompatíveis.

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
{"status":"ok","database":"up","environment":"neon-development"}
~~~

Com `PI4_DB_TARGET=local`, o campo `environment` é `postgresql-local`. O endpoint executa apenas uma consulta de verificação e responde HTTP 503 se a ligação falhar ou a identidade Neon não corresponder à branch, schema e role configurados. Reiniciar o Django depois de alterar o `.env`; um servidor que já estava em execução mantém o ambiente com que foi iniciado.

O React usa o proxy Vite para encaminhar `/api` ao Django local na porta 8000 (`PI4_DJANGO_PORT` pode alterar a porta). O Flutter também liga ao Django local, por exemplo no emulador Android com `--dart-define=PI4_API_BASE_URL=http://10.0.2.2:8000/api/v1`. Apenas o Django recebe o URI da Neon; nunca configurar credenciais da base de dados no React ou Flutter. O backoffice consome também dashboard, clínicas, encomendas, referências a pacientes, trabalhos, etapas e catálogo. O Flutter consulta o estado do workflow antes de aceder à fila.

## Organização

- config/: definições Django, configuração da ligação, URLs, ASGI e WSGI.
- apps/accounts/: users, roles, memberships e sessões existentes.
- apps/clinics/: clínicas.
- apps/catalog/: tipos de trabalho e etapas de catálogo.
- apps/orders/: encomendas, trabalhos e snapshots de etapas.
- apps/collaborators/: tabela existente de permissões de colaborador.
- apps/doctors/: entidades de médicos e respetivas associações a clínicas.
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
