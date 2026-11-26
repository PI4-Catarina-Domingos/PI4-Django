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

A configuração usa PI4_DB_NAME, PI4_DB_USER, PI4_DB_PASSWORD, PI4_DB_HOST, PI4_DB_PORT; PI4_DB_SCHEMA, por omissão pi4; DJANGO_SECRET_KEY, DJANGO_DEBUG e DJANGO_ALLOWED_HOSTS.

O Django aplica search_path=<PI4_DB_SCHEMA>,public na ligação, para resolver os nomes de tabela no schema real. A base local confirmada nesta auditoria é pi4_dev, com PostgreSQL 18.4. A aplicação não tenta criar ou alterar tabelas.

Os modelos em apps/ têm managed = False. Não executar migrate nem makemigrations nesta fase.

## Executar e verificar

~~~powershell
python manage.py check
python manage.py runserver 127.0.0.1:8000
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

O mapeamento foi confirmado em leitura direta da base local e está detalhado em docs/DATABASE-MAPPING.md. Os modelos não são um substituto do repositório de migrações SQL, que continua a ser a fonte das alterações ao schema.