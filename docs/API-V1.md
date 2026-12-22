# API v1 do laboratório

O backend comum é PI4-Django. As rotas abaixo são relativas a `/api/v1` e não levam barra final. O estado do serviço está em `GET /api/health`. As áreas Web usam cookie de sessão e `X-CSRFToken` obtido em `GET /auth/csrf` nas escritas. O cliente móvel usa exclusivamente `Authorization: Bearer …`. Os tokens são opacos. A API valida sessão, validade, revogação, perfil, permissões e associação à clínica.

## Sessões e administração

| Rotas | Operações |
|---|---|
| `/auth/login`, `/auth/session`, `/auth/logout` | POST com email e password, GET para restaurar, POST para revogar o cookie |
| `/auth/mobile/login`, `/auth/mobile/session`, `/auth/mobile/logout` | POST, GET e POST com as convenções móveis. Login devolve token, user e expiresAt. Logout responde 204 |
| `/auth/clinics/{id}`, `/auth/mobile/clinics/{id}` | GET de id e name com o canal indicado. ADMIN Web ou CLINIC da própria entidade |
| `/admin/users`, `/admin/collaborators`, `/admin/doctors` | ADMIN Web. GET e POST nas coleções, GET e PATCH em `/{id}`. Manter os envelopes existentes de utilizadores, colaboradores e médicos |
| `/admin/users/{id}/password`, `/admin/users/{id}/sessions/revoke` | ADMIN Web. POST de password ou objeto vazio. A revogação explícita usa a procedure auditada em DB-05 |
| `/admin/audit`, `/admin/audit/{id}` | ADMIN Web. Apenas GET. Filtros actorUserId, entityId, operation e entityType. Pesquisa por entidade ou operação, ordenação por occurredAt |
| `/dashboard` | ADMIN Web. GET devolve orders, pendingOrders, works, stages e activeCollaborators |

## Convenções de DB-05

As respostas têm `data`. Listas de registos acrescentam `page` com `limit`, `hasMore` e `nextCursor`. Para a próxima página enviar `cursor` decimal devolvido pelo servidor. O limite é 20 por omissão e aceita 1 a 100. A ordenação `sort` admite prefixo `-` para ordem decrescente. Usar `q` com até 200 caracteres. Os identificadores são UUID e os instantes ISO 8601 com fuso. As listas usam id para desempate. Alterações concorrentes podem deslocar registos entre páginas.

GET e PATCH devolvem 200. POST de criação devolve 201. Erros dos recursos novos seguem `{"error":{"code":"VALIDATION_ERROR","message":"…"}}`. Falhas de sessão devolvem 401, falta de permissão ou CSRF 403, registo ausente ou de outra clínica 404, método inválido 405, conflito 409, corpo acima de 64 KiB 413, validação 422 e módulo ou serviço indisponível 503. Alguns contratos anteriores de autenticação e administração conservam as suas mensagens e códigos originais.

| Rotas | Operações e âmbito |
|---|---|
| `/clinics`, `/clinics/{id}` | GET por ADMIN ou CLINIC limitada à sua ficha. POST e PATCH por ADMIN. Campos name obrigatório na criação, nif com 9 dígitos, email, phone, address e active. Contactos e NIF admitem null. Filtrar por active e ordenar por name ou createdAt |
| `/clinics/reports` | GET no mesmo âmbito. Filtros opcionais clinicId, from e to inclusivos. Datas sem hora abrangem o dia local de Lisboa. Devolve summary, byWorkType e monthly. `distinctDoctors` conta médicos com associação ativa à clínica; `distinctPatients` conta nomes de pacientes presentes nas encomendas e não identifica pessoas únicas. |
| `/patients`, `/patients/{id}` | GET por ADMIN ou CLINIC no seu âmbito. Referência histórica por encomenda, id igual a orderId. Filtro clinicId, ordenação por name ou createdAt. Não agrupa homónimos |
| `/orders`, `/orders/{id}` | GET por ADMIN ou CLINIC no seu âmbito. Filtros status e clinicId. Com cadastro ativo, patientId filtra pelo UUID da ficha. Ordenar por createdAt, patient ou status. POST por ADMIN ou colaborador com canCreateOrders. Só ADMIN pode indicar clinicId. PATCH com clinicId por ADMIN para associar uma encomenda sem clínica |
| `/orders/{id}/works` | POST com workTypeId por ADMIN ou colaborador com canCreateWorks. Encomenda em Novo ou Por aceitar. O trigger bloqueia a encomenda e copia a definição ativa por ordem. Máximo de 50 trabalhos |
| `/work-types`, `/work-types/{id}` | GET por ADMIN ou colaborador com canCreateWorks, limitado a tipos ativos para o colaborador. Filtro active, ordenação por name. ADMIN cria por POST e altera por PATCH. stages é uma lista ordenada de nomes na escrita e de objetos id, position e name na leitura |
| `/admin/works` | GET por ADMIN. Filtros workTypeId e orderId, pesquisa por referência ou nome capturado, ordenação por typeName ou position |
| `/works/{id}`, `/works/{id}/stages` | GET por ADMIN dos dados históricos. A clínica vê os trabalhos no detalhe da sua encomenda sem etapas internas |
| `/orders/{id}/status` | PATCH por ADMIN para Por aceitar e Aceite quando o workflow está ativo. A execução determina os estados seguintes |

Exemplo de criação de um tipo e das respetivas etapas.

```json
{"name":"Coroa","active":true,"stages":["Preparação","Revisão"]}
```

Exemplo de criação de encomenda sem cadastro prévio.

```json
{"doctor":{"name":"Médico sintético"},"patient":{"name":"Paciente sintético"},"clinicId":null,"works":[]}
```

Cada item opcional em works contém apenas workTypeId. A criação com trabalhos exige as duas permissões. Uma falha reverte encomenda, trabalhos, etapas e auditoria. As configurações são desativadas com active=false. O contrato não oferece eliminação de histórico, avanço arbitrário ou criação direta de encomendas pela clínica.

## Fichas e opções operacionais

`GET /operations/capabilities` devolve `data.patientRecords` e `data.workflow`. O segundo é sempre falso para a clínica. Em DB-05 estão ambos desligados. As rotas de escrita novas devolvem 503 quando a respetiva função está desligada. O registo histórico de `/patients` continua disponível.

| Rota | Contrato |
|---|---|
| `/patient-records` | GET por ADMIN ou CLINIC no seu âmbito. Filtrar por clinicId e active, pesquisar por q e ordenar por name ou createdAt. POST por ADMIN com name e clinicId de uma clínica ativa. Devolve id, clinicId, name, active, revision e createdAt |
| `/patient-records/{id}` | GET no mesmo âmbito. PATCH por ADMIN com expectedRevision e name ou active. Uma revisão desatualizada devolve 409. Desativar a ficha impede novas associações |
| `/orders` | POST por ADMIN aceita `"patient":{"id":"UUID"}` com a mesma clinicId ou o nome livre habitual. A encomenda preserva o nome original. GET de detalhe inclui patient.id se existir ligação explícita |
| `/admin/eligibilities` | GET por ADMIN Web dos colaboradores ativos e respetivo estado eligible. Lista paginada com q, eligible e sort por name |
| `/admin/eligibilities/{userId}` | PATCH por ADMIN Web com `{"active":true}` ou false. A remoção é recusada com 409 enquanto existirem execuções atribuídas em aberto |
| `/clinics/{id}/orders` | GET Web de compatibilidade. Exige conta ADMIN ou CLINIC ativa da própria clínica. Devolve até 200 referências recentes. Usar `/orders` para paginação |

## Aplicações móveis e OP-01

A app Clínica consulta também as fichas ativas e as respetivas encomendas quando o cadastro está disponível. Lê `/mobile/clinic/doctors`, `/patients` e `/orders`. O [contrato móvel anterior](CLINIC-PROFILE-API.md) mantém o agrupamento de nomes em `/mobile/clinic/patients` para compatibilidade. O odontograma continua sem persistência.

O Colaborador usa `/works/capabilities` e [o contrato operacional](OPERATIONAL-API.md). Na Neon a resposta é 200 com available=false. A fila em `/works` é exclusiva do canal operacional. Execuções, eventos, notas, documentos e notificações continuam limitados ao ensaio local. Aí pode usar GET e POST em `/works/{id}/notes` e `/works/{id}/documents`, GET em `/works/{id}/documents/{documentId}` e `/notifications`, POST em `/notifications/{id}/read` e `/notifications/read-all`. O upload usa multipart e campo file. Notas usam content e opcionalmente stageId.

## Sincronização Mobile

`POST /mobile/sync` requer Bearer de CLINIC ou COLLABORATOR. O servidor determina a clínica ou a fila elegível. A projeção contém identificadores, estados e metadados operacionais, sem nomes clínicos nem documentos. Sem workflow disponível, a projeção do colaborador fica vazia.

Enviar `offset` (inicialmente 0), `known` (mapa de IDs para versões da página) e `since` (cursor anterior, se existir). Se `unchanged` for verdadeiro, manter a projeção. Caso contrário, percorrer `next` em páginas de 80 com `snapshot` igual ao novo `cursor`. Usar `ids` e `versions` como lista completa da página, aplicar `changes` e descartar IDs ausentes ao terminar. Um 409 exige recomeçar. `serverAt` indica o instante da sincronização.

Comandos, notas e documentos aceitam um UUID em `Idempotency-Key`. Após uma resposta perdida, o colaborador elegível consulta `GET /mobile/receipts/{key}` com o mesmo utilizador. A resposta inclui `workId` e `action` ou `data: null` se a operação não for encontrada. A ausência de comprovativo não autoriza repetir a escrita automaticamente. Nas execuções, `activeSeconds` desconta as pausas, incluindo a pausa em curso.

## Validação local

Em PI4-Django, com os quatro repositórios na mesma pasta e PostgreSQL 18 disponível, executar `python scripts/test-core-postgres.py --web` para o migrador, grants, Django e cliente React. Usar `--db05` para a compatibilidade sem OP-01. Para Android, definir `PI4_ANDROID_DEVICE` e executar `python scripts/test-core-postgres.py --clinic --collaborator`. O percurso do colaborador requer OP-01. Os testes criam clusters descartáveis e usam apenas contas sintéticas.
