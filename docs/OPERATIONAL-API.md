# OP-01 · API operacional

O prefixo é `/api/v1` e as respostas privadas usam `Cache-Control: no-store`. O workflow exige as migrations 001–013 e os grants de execução. No PostgreSQL local requer `PI4_OPERATIONAL_WORKFLOW_ENABLED=true` em `pi4_core_test` ou `pi4_operational_test`. Na Neon, o servidor exige a branch development, a role runtime validada e `PI4_NEON_READ_ONLY=false`. A cada verificação consulta a permissão efetiva de execução de `pi4.submit_order(uuid,uuid,text)`. A instalação na development reserva esta permissão até à ativação. Revogá-la desativa também as filas e comandos de execução. `PI4_OPERATIONAL_WORKFLOW_ENABLED=false` permite ainda desligar a funcionalidade num processo Django. A API Django e os clientes dispensam o servidor Node legado.

## Aceitação e acesso

O ADMIN Web concede elegibilidade explícita em `/admin/eligibilities/{userId}`. As permissões de criação de encomendas e de trabalhos são independentes da elegibilidade. Em `PATCH /orders/{id}/status`, o ADMIN passa de `Novo` a `Por aceitar` e depois a `Aceite`. A aceitação exige pelo menos um trabalho e fecha a lista. A procedure `pi4.submit_order` cria o workflow e as execuções numa única transação com o evento administrativo. O primeiro START coloca a encomenda em processamento. A conclusão de todas as etapas de todos os trabalhos encerra-a.

O colaborador vê os trabalhos disponíveis, os atribuídos a si e o histórico de trabalhos concluídos em que participou. A fila pessoal mostra a última etapa quando concluída pelo próprio. O detalhe de uma etapa disponível atribuída à sessão inclui `recipients` com id e nome dos outros colaboradores elegíveis. O encaminhamento exige `assigneeId` de um desses destinatários. A API volta a verificar a elegibilidade sob lock. A clínica tem acesso ao estado da encomenda e aos nomes dos trabalhos, sem acesso ao histórico técnico, operadores, documentos ou notificações internas.

## Consulta e comandos

| Rota | Autorização | Resposta `200` |
|---|---|---|
| `GET /works/capabilities` | Bearer móvel de uma sessão ativa COLLABORATOR, sem cookie Web | Disponibilidade do schema e elegibilidade explícita |
| `GET /works?assignee=me` | Bearer móvel elegível | Trabalhos atribuídos à identidade da sessão, incluindo o trabalho concluído pelo responsável |
| `GET /works?assignee=unassigned&status=AVAILABLE` | Bearer móvel elegível | Trabalhos disponíveis sem responsável |
| `GET /works/{workId}` | Bearer móvel elegível com acesso ao recurso | Projeção técnica mínima, sem paciente ou clínica |
| `GET /works/{workId}/stages` | Bearer móvel elegível com acesso ao recurso | Snapshots ordenados |
| `GET /works/{workId}/executions` | Bearer móvel elegível com acesso ao recurso | Estados, revisão, responsável e datas |
| `GET /works/{workId}/events` | Bearer móvel elegível com acesso ao recurso | Histórico paginado com motivo de pausa/encaminhamento no alvo isolado |
| `POST /works/{workId}/execution-commands` | Bearer móvel elegível com acesso ao recurso | Transição atómica e evento persistido |
| `GET /works/{workId}` | Sessão Web ADMIN | UUID do trabalho e da encomenda, posição, tipo e etapas capturadas |
| `GET /works/{workId}/stages` | Sessão Web ADMIN | Lista ordenada de snapshots com UUID, posição e nome |

O ADMIN Web também pode consultar execuções e eventos e usar as rotas de notas e documentos dos trabalhos aceites. Todas as escritas Web exigem CSRF. As credenciais Web e Bearer são mutuamente exclusivas.

A fila exige `assignee=me` ou `assignee=unassigned`. Aceita filtros `status`, `q`, `type` e `stage` e ordenação `sort=id` ou `updated`. Filas, eventos, notas, documentos e notificações usam `data` e `page` com `limit` de 1 a 100, `hasMore` e `nextCursor` decimal. O limite por omissão é 20.

Exemplo de resposta administrativa para um trabalho existente. Os nomes são os capturados no trabalho. Os campos técnicos ou clínicos cuja representação está pendente ficam fora da resposta.

```json
{
  "data": {
    "id": "33333333-3333-4333-8333-333333333333",
    "orderId": "11111111-1111-4111-8111-111111111111",
    "position": 1,
    "workTypeId": "22222222-2222-4222-8222-222222222222",
    "typeName": "Prótese",
    "stages": [{"id":"44444444-4444-4444-8444-444444444444","position":1,"name":"Preparação"}]
  }
}
```

`401` indica sessão ausente ou inválida para o canal, `403` indica perfil ou combinação de credenciais recusada e `404 NOT_FOUND` indica um UUID de trabalho inexistente após autorização administrativa. `503 DATABASE_UNAVAILABLE` indica falha da base. A indisponibilidade de produção vem no endpoint de capacidades, em vez de uma fila vazia ou dados de demonstração.

Os comandos exigem `action`, `executionId` e `expectedRevision` da execução. A API serializa encomenda, workflow e execuções, verifica a sessão e a atribuição e grava a alteração, os eventos e a sucessora na mesma transação. Repetir uma revisão antiga não cria um segundo evento. Após conflito, recarregar o detalhe. Não há armazenamento de respostas para replay por chave de idempotência.

| Comando | Precondição | Efeito |
|---|---|---|
| `CLAIM` | `AVAILABLE`, sem responsável, colaborador elegível | Atribui ao utilizador da sessão e gera evento. |
| `START` | `AVAILABLE`, atribuída ao próprio | Abre execução, regista `startedAt` e evento. |
| `PAUSE` | `IN_PROGRESS`, responsável da sessão, `reason` com conteúdo | Regista pausa e justificação. |
| `RESUME` | `PAUSED`, responsável da sessão e uma pausa em aberto | Fecha a pausa e mantém o início original e a justificação. |
| `COMPLETE` | `IN_PROGRESS`, responsável da sessão e indicação explícita da sucessora ou do fim | Conclui a execução atual e disponibiliza apenas a sucessora validada. |
| `FORWARD` | `AVAILABLE`, atribuída ao próprio, destinatário ativo e elegível e `reason` com conteúdo | Altera o responsável e regista o evento. |

Conclusão com sucessora explícita e sem atribuição inicial.

```json
{
  "action": "COMPLETE",
  "executionId": "55555555-5555-4555-8555-555555555555",
  "expectedRevision": 7,
  "nextStageId": "66666666-6666-4666-8666-666666666666"
}
```

A resposta bem-sucedida devolve as revisões, execução atualizada, sucessora quando existir e UUIDs dos eventos. Motivo vazio resulta em `422 VALIDATION_ERROR`. Uma transição inválida, sucessora inesperada ou revisão desatualizada resultam em `409`. Recursos fora do âmbito autorizado respondem `404`. A conclusão exige `nextStageId` igual à sucessora sequencial esperada, ou explicitamente `null` no fim. O servidor só conclui uma etapa por comando.

## Colaboração privada

- `GET/POST /works/{id}/notes` aceita `content` com 1 a 4000 caracteres e `stageId` opcional do mesmo trabalho.
- `GET/POST /works/{id}/documents` recebe multipart com `file` e `stageId` opcional. PDF, JPEG, PNG e STL admitem até 50 MiB. A API valida extensão, assinatura e tamanho, guarda ficheiros sob uma chave opaca em `PI4_PRIVATE_DOCUMENT_ROOT` e remove o ficheiro se falhar a transação.
- `GET /works/{id}/documents/{documentId}` revalida o acesso, tamanho e SHA-256 antes de entregar um anexo. Os metadados devolvidos aos utilizadores autorizados omitem o caminho e o digest.
- `GET /notifications` devolve notificações do destinatário ainda autorizado, com `unreadCount`. `POST /notifications/{id}/read` e `POST /notifications/read-all` marcam leitura sem repetir a notificação. Não se enviam mensagens externas.

## Verificação

Em PI4-Django, `python scripts/test-core-postgres.py --web` usa a role restrita. `python scripts/test-operational-postgres.py` acrescenta concorrência e injeção de falhas com privilégios de criação de triggers apenas no cluster descartável. `python scripts/test-operational-postgres.py --android` usa o mesmo servidor de ensaio restrito do cliente Web. Definir `PI4_ANDROID_DEVICE` com o emulador a utilizar.

A política de elegibilidade, aceitação, sucessão e encaminhamento descrita é a ensaiada localmente. A ativação partilhada exige aprovação. Cancelamentos, reaberturas, reatribuição administrativa forçada, retenção e armazenamento externo não são operações deste contrato.

## Fichas de pacientes e odontograma (014)

Após a migration `014_patient_details_odontogram.sql`, o módulo de pacientes e odontograma expõe os seguintes contratos:

### Capacidades e catálogo FDI

| Rota | Autorização | Resposta `200` |
|---|---|---|
| `GET /odontogram/capabilities` | `ADMIN`, `CLINIC` ou `COLLABORATOR` | `{ patientRecords, patientDetails, odontogram }` |
| `GET /tooth-definitions` | `ADMIN`, `CLINIC` ou `COLLABORATOR` | Lista ordenada dos 52 códigos FDI (`11–48`, `51–85`) |

### Fichas completas de pacientes

- `GET /patient-records` aceita `q` (pesquisa por nome, NIF, email ou telefone), `gender` (`Feminino`, `Masculino`, `Outro`), `active`, `clinicId`, `sort` (`name`, `createdAt`, `updatedAt`, com `-` para descendente), `limit` e `cursor`.
- `POST /patient-records` (`ADMIN`) e `PATCH /patient-records/{id}` (`ADMIN`, exige `expectedRevision`) suportam os campos opcionais `gender`, `age` (`0..130`), `birthDate` (`YYYY-MM-DD`, `<= hoje`), `phone` (`<= 30`), `email`, `nif` (9 dígitos únicos por clínica) e `notes` (`<= 4000`).
- `CLINIC` tem apenas acesso de leitura (`GET`) às fichas da sua própria clínica.

### Odontograma clínico e de trabalhos

| Rota | Autorização | Comportamento |
|---|---|---|
| `GET /patient-records/{id}/odontogram` | `ADMIN` ou `CLINIC` (da própria clínica) | Devolve `teeth` (`status`: `INTERVENED`, `PLANNED`, `MISSING`, `COMPLETED`, `notes`) e referências `workTeeth` |
| `PUT /patient-records/{id}/odontogram` | Apenas `ADMIN` | Substitui o conjunto de dentes do paciente sob `FOR UPDATE` e audita `PATIENT_ODONTOGRAM` |
| `GET /works/{workId}/odontogram` | `ADMIN`, `CLINIC` (própria clínica) ou `COLLABORATOR` (Bearer elegível com acesso) | Dentes e notas clínicas associados ao trabalho |
| `PUT /works/{workId}/odontogram` | `ADMIN` ou `CLINIC` | Atualiza `work_teeth` sob `FOR SHARE OF o`; `CLINIC` recebe `409 CONFLICT` se a encomenda já foi aceite (`status` fora de `Novo` / `Por aceitar`) |
