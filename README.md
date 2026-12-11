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
| `neon` | Destino recomendado para a equipa. `NEON_RUNTIME_DATABASE_URL` deve ser a ligação **direta, sem pooler**, do role `pi4_runtime_development` a `neondb`, com `PI4_NEON_BRANCH_ID=br-icy-hall-bjuudymk` e `PI4_DB_SCHEMA=pi4`. O Django força `verify-full` e `channel_binding=require`; nunca usar `neondb_owner` como role da aplicação. Se o libpq não encontrar raízes no sistema, apontar `PI4_NEON_CA_FILE` para um bundle PEM de CAs de confiança. |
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

O role runtime foi provisionado na Neon development com `LOGIN`, sem herança, ownership, DDL, privilégios sobre sequences ou mutação do audit log. Obter a credencial através do gestor de segredos aprovado pela equipa; não a enviar por chat. Se a validação TLS falhar no Windows, gerar um bundle a partir das raízes confiadas pelo sistema e configurar o respetivo caminho em `PI4_NEON_CA_FILE`:

~~~powershell
@'
import base64, os, ssl
from pathlib import Path

output = Path(os.environ["LOCALAPPDATA"]) / "PI4" / "neon-root-ca.pem"
output.parent.mkdir(parents=True, exist_ok=True)
with output.open("w", encoding="ascii", newline="\n") as bundle:
    for certificate, encoding, _ in ssl.enum_certificates("ROOT"):
        if encoding == "x509_asn":
            encoded = base64.b64encode(certificate).decode("ascii")
            lines = [encoded[i:i + 64] for i in range(0, len(encoded), 64)]
            bundle.write("-----BEGIN CERTIFICATE-----\n")
            bundle.write("\n".join(lines) + "\n")
            bundle.write("-----END CERTIFICATE-----\n")
print(output)
'@ | .\.venv\Scripts\python.exe -
~~~

O PostgreSQL local continua disponível selecionando `PI4_DB_TARGET=local` e preenchendo as variáveis locais no `.env`. A aplicação não alterna silenciosamente entre destinos.

### Estado de provisionamento Neon

O preflight confirmou `neondb` na branch `br-icy-hall-bjuudymk`, ligação direta e ledger 001/002 antes de alterações. Foram aplicadas e verificadas as migrations `003_doctors.sql`, `004_doctors_status.sql` e `005_admin_audit.sql`; os ficheiros 006–008 e restantes propostas não foram aplicados. A role `pi4_runtime_development` foi criada e validada com privilégios mínimos. A contagem após a configuração foi de 19 utilizadores, 0 médicos e 0 eventos de auditoria; não houve seed nem transferência de dados locais. Nenhuma alteração foi feita em production.

O workflow de produção móvel continua indisponível na Neon por depender de schema experimental não aprovado e de uma feature flag que permanece desativada. As rotas React de encomendas, clínicas e tipos de trabalho ainda não estão registadas no Django; mudar a base de dados não implementa essas APIs.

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
{"status":"ok","database":"up","environment":"neon-development"}
~~~

Com `PI4_DB_TARGET=local`, o campo `environment` é `postgresql-local`. O endpoint executa apenas uma consulta de verificação e responde HTTP 503 se a ligação falhar ou a identidade Neon não corresponder à branch, schema e role configurados. Reiniciar o Django depois de alterar o `.env`; um servidor que já estava em execução mantém o ambiente com que foi iniciado.

O React usa o proxy Vite para encaminhar `/api` ao Django local na porta 8000 (`PI4_DJANGO_PORT` pode alterar a porta). O Flutter também liga ao Django local, por exemplo no emulador Android com `--dart-define=PI4_API_BASE_URL=http://10.0.2.2:8000/api/v1`. Apenas o Django recebe o URI da Neon; nunca configurar credenciais da base de dados no React ou Flutter. O Django implementa autenticação, utilizadores, colaboradores, médicos e autenticação móvel. As rotas de encomendas/tipos de trabalho e gestão de clínicas chamadas pelo React não estão atualmente registadas no Django; essas páginas não ficam integradas apenas por mudar a base. O Flutter usa autenticação móvel, mas o workflow de produção continua bloqueado por schema não aprovado e por uma feature flag que não ativa na Neon.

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
