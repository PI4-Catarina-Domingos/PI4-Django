# PI4-Django · Recuperação do staging no Render

## P0.3B · 28/12/2026

Serviço existente **catarinadomingoslab-api**, projeto Laboratório Catarina Domingos, ambiente Staging. Usar a raiz de `PI4-Catarina-Domingos/PI4-Django`, Python 3.14, branch `main` e Auto-Deploy desativado. A branch de correção `fix/p0-django-deployment` parte de `ab63708`, que inclui `2f167f9` da integração anterior.

O [build consultado no Render](https://dashboard.render.com/web/srv-dcogqfmk1f9s73bms5n0/deploys/dep-dcpbu6flot8c73d0vdag) das 19h57 falhou em `ab63708`. O Django já chegou à validação do URI Neon. O erro anterior «Render reservado a staging» ocorre quando `PI4_DB_TARGET` não é exatamente `staging`. A rejeição do URI ocorre **antes de abrir a ligação**. Não permite inferir se a role existe ou se a senha é válida.

Em Environment estavam visíveis nove nomes. Faltavam `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, `DJANGO_CSRF_TRUSTED_ORIGINS`, `PI4_R2_ENDPOINT` e os quatro campos `KEY` e `SECRET` dos dois buckets. Os valores do painel não foram revelados. O modelo inclui ainda três opções com valores por omissão já seguros. Confirmar novamente as chaves antes da publicação.

## 1. Configuração do serviço existente

Comparar Settings com [render.yaml](../render.yaml). Estes são os comandos de referência do repositório. Um serviço criado manualmente pode ter definições diferentes. Não criar um segundo serviço ou Blueprint.

**Build Command**

```sh
python -m pip install -r requirements.txt && python -m pip check && python manage.py check --deploy --fail-level WARNING
```

**Start Command**

```sh
gunicorn config.wsgi:application --bind 0.0.0.0:$PORT --workers 1 --threads 4 --timeout 60 --error-logfile - --log-level warning
```

**Health Check Path** · `/api/health` sem barra final. Deixar o pre-deploy vazio. Nenhum destes comandos executa migrations.

O [Render termina TLS no balanceador](https://render.com/docs/web-services) e encaminha HTTP para Gunicorn. Manter a entrada da aplicação atrás de um proxy de confiança que substitua `X-Forwarded-Proto` e impeça o envio direto desse cabeçalho por clientes. O [Django](https://docs.djangoproject.com/en/6.0/ref/settings/#secure-proxy-ssl-header) reconhece o valor `https`, redireciona HTTP e valida o Host explícito. Não abrir os hosts com `*` nem confiar em `X-Forwarded-Host`.

Em staging, o cabeçalho esperado é `Strict-Transport-Security: max-age=3600; includeSubDomains; preload`. Manter todos os subdomínios subordinados ao host da API exclusivamente em HTTPS. A duração inicial permanece em uma hora. A diretiva não inscreve o domínio na [lista de preload](https://hstspreload.org/), que exige pelo menos um ano. Nenhum pedido de inclusão faz parte deste procedimento.

## 2. Environment

Usar [staging.env.example](../staging.env.example) como lista das **20 chaves**. Os sete campos vazios são intencionais. Preencher apenas no gestor de segredos do serviço. Evitar importar o modelo por preencher ou substituir segredos existentes. O [Render fornece](https://render.com/docs/environment-variables) `RENDER=true`, `PORT` e `RENDER_EXTERNAL_HOSTNAME`. Não os definir manualmente. O Django não carrega o ficheiro local `.env` em staging.

| Grupo | Valores e verificações |
| --- | --- |
| Django | `DJANGO_SECRET_KEY` aleatória, exclusiva, persistente, com pelo menos 50 caracteres e 12 distintos, sem prefixo `django-insecure-`. `DJANGO_ALLOWED_HOSTS=catarinadomingoslab-api.onrender.com`. `DJANGO_CSRF_TRUSTED_ORIGINS=https://catarinadomingoslab.vercel.app`. Listas por vírgula, sem espaços, curingas, portas ou caminhos. Só as origens levam `https://`. |
| Neon | Projeto `withered-term-06684353`. Usar `PI4_DB_TARGET=staging`. Tanto `PI4_NEON_BRANCH_ID` como `PI4_APPROVED_STAGING_BRANCH` devem ser `br-soft-pine-bjdi08p1`. O runtime aprovado usa `PI4_NEON_READ_ONLY=false`. A escrita exige validação prévia da base. A pré-verificação em leitura pode usar `true`. |
| URI | `PI4_STAGING_DATABASE_URL` contém apenas o URI indicado abaixo. Não definir `NEON_RUNTIME_DATABASE_URL` ou credenciais de proprietário. A CA de certifi é usada por omissão. O cliente impõe `verify-full` e `channel_binding=require`. |
| R2 | `PI4_STORAGE=r2`. `PI4_R2_ENDPOINT=https://<account-id>.eu.r2.cloudflarestorage.com` com 32 dígitos hexadecimais minúsculos e sem barra final, conforme a [jurisdição EU](https://developers.cloudflare.com/r2/reference/data-location/). `PI4_R2_PRIVATE_BUCKET=catarinadomingoslab-private-staging` e `PI4_R2_SITE_BUCKET=catarinadomingoslab-site-staging`. |
| Credenciais S3 | `PI4_R2_PRIVATE_KEY` e `PI4_R2_PRIVATE_SECRET` para o bucket privado. `PI4_R2_SITE_KEY` e `PI4_R2_SITE_SECRET` para o site. Cada par contém um Access Key ID e a respetiva Secret Access Key. Usar dois pares independentes limitados ao respetivo bucket. |
| Proteções | `PI4_ODONTOGRAM_WRITES_ENABLED=false`. Os três valores por omissão explicitados são `DJANGO_DEBUG=false`, `PI4_DB_SCHEMA=pi4` e `PI4_OPERATIONAL_WORKFLOW_ENABLED=false`. Em staging a auditoria administrativa e o registo de acessos ficam ativos automaticamente. |

Formato da ligação direta da branch de staging, numa só linha e sem aspas no painel

```text
postgresql://pi4_runtime_staging:<senha-codificada>@<host-direto-neon>:5432/neondb?sslmode=verify-full&channel_binding=require
```

Substituir os dois campos entre `<>`. Usar o hostname real `ep-….neon.tech` do endpoint direto, sem `-pooler`. Codificar caracteres reservados da senha uma única vez. Não colar um comando psql, o nome da variável, opções extras ou o URI de outra branch. Se a role de staging ainda não existir, interromper a publicação.

O contrato é compatível com `PI4-Database@66977b7` em `fix/p0-staging-runtime`. A ligação usa `search_path=pg_catalog,pi4,pg_temp`. O guard verifica identidade, USAGE, ausência de privilégios administrativos, proteção do ledger e das revisões e INSERT limitado em `access_events`. A validação local de configuração não certifica o estado da Neon.

## 3. Publicação futura, mediante autorização

1. Rever o commit local com `git diff origin/main...fix/p0-django-deployment`. Atualizar as referências e confirmar que `git merge-base --is-ancestor origin/main fix/p0-django-deployment` termina com código 0. Se a base tiver avançado, parar para rever a integração.
2. Após autorização de publicação Git, usar `git push -u origin fix/p0-django-deployment`, abrir PR para `main`, validar o CI e aguardar revisão e autorização de integração. Registar o SHA efetivo em `main` depois da integração.
3. Antes do deploy, validar a identidade de staging, o ledger 001–016 e as permissões efetivas da role em leitura conforme `PI4-Database/docs/NEON-014-HANDOVER.md`. Parar perante objetos com ledger vazio, discrepâncias ou role em falta. Confirmar a jurisdição EU e as permissões separadas nos buckets existentes. Não executar migrations ou provisionamento como parte do build.
4. Em Settings do serviço existente, conferir branch, Auto-Deploy, comandos e health check. Em Environment, conferir o modelo e selecionar [Save only](https://render.com/docs/configure-environment-variables) para evitar um deploy antecipado. Manter as escritas clínicas desligadas.
5. Apenas com autorização de deploy, selecionar [Manual Deploy → Deploy a specific commit](https://render.com/docs/deploys) e escolher o SHA aprovado de `main`. Verificar o resultado do build, arranque e health check.
6. Confirmar diretamente a resposta HTTPS sem seguir redirecionamentos nem enviar credenciais.

```sh
curl -i https://catarinadomingoslab-api.onrender.com/api/health
```

Exigir **HTTP 200**, o cabeçalho HSTS e o JSON `{"status":"ok","database":"up","environment":"neon-staging"}`. O [health check do Render](https://render.com/docs/health-checks) aceita também 3xx, pelo que o indicador verde pode corresponder a um redirecionamento. Um 503 requer rever a ligação, a identidade e os privilégios. O endpoint não testa o R2.

Com uma sessão sintética autorizada, confirmar `data.odontogramWritesEnabled=false` em `/api/v1/odontogram/capabilities`. Sem sessão, 401 é esperado. Manter pendente a ativação do proxy Vercel até à aceitação da API. Os APKs de staging já apontam para `https://catarinadomingoslab-api.onrender.com/api/v1`.

## 4. Segurança, privacidade e riscos residuais (PRIV-01 / SEC-01)

- **Escrita clínica do odontograma:** desativada por omissão (`PI4_ODONTOGRAM_WRITES_ENABLED=false`) no backend (`403 ODONTOGRAM_WRITES_DISABLED`), Web e Mobile.
- **Armazenamento:** `apps/core/storage.py` exige endpoint HTTPS R2 válido, buckets distintos, chaves distintas, nomes UUID opacos, `IfNoneMatch="*"`, validação de tamanho e SHA-256 antes de devolver stream, e bloqueia symlinks / path traversal no modo local.
- **Auditoria de acessos (`016_access_events.sql`):** regista apenas metadados (`actor_id`, `occurred_at`, `resource`, `resource_id`), nunca conteúdo clínico, texto de pesquisa ou nomes de ficheiros.
- **Riscos residuais documentados:**
  - `Pillow 13.0.0`: manter acompanhamento de advisories de segurança antes de produção.
  - `SECURE_HSTS_SECONDS=3600` e `PI4_PUBLIC_INDEX=false`: dependentes do domínio definitivo e validação final antes de produção.
  - **Conformidade legal RGPD:** não declarada como definitiva. Prazos de retenção, contratos de subcontratação (Neon, Render, Vercel, Cloudflare), base jurídica, contactos do responsável pelo tratamento e eventual AIPD/DPIA aguardam validação competente.
