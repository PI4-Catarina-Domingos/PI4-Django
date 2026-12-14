# API operacional do colaborador

Sprint 3.5 · 02/12/2026

O Django já permite ao administrador ler um trabalho e as suas etapas capturadas em PostgreSQL. A sessão móvel real pode consultar a disponibilidade da produção. As filas, a execução e o histórico dependem de estados e relações que o schema atual ainda não representa.

## Ponto de partida

| Componente | Evidência relevante |
|---|---|
| PI4-Database | As migrations 001/002 guardam `orders`, `works`, `work_stages`, tipos/etapas de catálogo, utilizadores, roles, sessões e duas permissões de criação. Os snapshots são imutáveis. Faltam aceitação, autorização por recurso, atribuição, execuções, pausas, revisões e eventos de produção. |
| PI4-Django | `apps/orders/models.py` e `apps/catalog/models.py` já mapeiam o schema com `managed=False`. `api/v1/mobile_auth.py` autentica o colaborador por Bearer móvel. Antes da sprint, o Django não publicava rotas de trabalhos. |
| PI4-API | `GET/POST /api/v1/orders`, `GET /api/v1/orders/{id}` e `GET /api/v1/work-types` servem de referência para UUIDs, ordenação e snapshots. A autorização da rota de encomendas destina-se a ADMIN e CLINIC, sem permissões de produção para colaboradores. |
| PI4-Web | `planning/architecture/API-CONTRACT.md`, `BUSINESS-RULES.md` e `OPEN-DECISIONS.md` distinguem requisitos e propostas. Os fluxos do protótipo de execução não constituem autorização para modelar a produção. |
| PI4-Mobile-Clinica | `ApiAuthRepository` fornece a sessão real. O `_ApiWorkspace` mantém Trabalhos indisponível. `Work`, `WorkStage`, `HistoryEvent`, `WorkDetailPage`, `ExecutionPage` e `ProductionSheet` são referências para a adaptação da interface. As transições locais e fixtures pertencem ao percurso de protótipo e testes. |

Regras preservadas: um trabalho pertence a uma encomenda e herda a clínica. Alterar o catálogo não altera os snapshots dos trabalhos existentes. As permissões de criar encomendas e criar trabalhos são independentes e não concedem atribuição nem execução. O perfil CLINIC não recebe nomes, estados ou histórico interno das etapas.

## Rotas implementadas

Prefixo `/api/v1`. As respostas usam `Cache-Control: no-store`. As rotas administrativas de snapshots continuam apenas de leitura. As rotas móveis operacionais abaixo só ativam no PostgreSQL isolado `pi4_operational_test`, com `PI4_OPERATIONAL_WORKFLOW_ENABLED=true` e schema experimental completo.

| Rota | Autorização | Resposta `200` |
|---|---|---|
| `GET /works/capabilities` | Bearer móvel de uma sessão ativa COLLABORATOR, sem cookie Web | Disponibilidade do schema e elegibilidade explícita |
| `GET /works?assignee=me` | Bearer móvel elegível | Trabalhos atribuídos à identidade da sessão, incluindo o trabalho concluído pelo responsável |
| `GET /works?assignee=unassigned&status=AVAILABLE` | Bearer móvel elegível | Trabalhos disponíveis sem responsável |
| `GET /works/{workId}` | Bearer móvel elegível com acesso ao recurso | Projeção técnica mínima, sem paciente ou clínica |
| `GET /works/{workId}/stages` | Bearer móvel elegível com acesso ao recurso | Snapshots ordenados |
| `GET /works/{workId}/executions` | Bearer móvel elegível com acesso ao recurso | Estados, revisão, responsável e datas |
| `GET /works/{workId}/events` | Bearer móvel elegível com acesso ao recurso | Histórico paginado; motivo de pausa/encaminhamento no alvo isolado |
| `POST /works/{workId}/execution-commands` | Bearer móvel elegível com acesso ao recurso | Transição atómica e evento persistido |
| `GET /works/{workId}` | Sessão Web ADMIN | UUID do trabalho e da encomenda, posição, tipo e etapas capturadas |
| `GET /works/{workId}/stages` | Sessão Web ADMIN | Lista ordenada de snapshots com UUID, posição e nome |

Exemplo do endpoint móvel com o schema atual.

```json
{"data":{"available":false,"reasonCode":"PRODUCTION_NOT_CONFIGURED"}}
```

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

Com `PI4_DB_TARGET=local`, nome de base diferente de `pi4_operational_test`, schema ausente ou sem a opção explícita acima, as capacidades continuam a devolver `PRODUCTION_NOT_CONFIGURED`. A condição de nome de base é intencional: impede ativação acidental na base local de desenvolvimento.

## Contrato operacional e decisões pendentes

Os contratos abaixo estão implementados apenas no alvo isolado; a autorização de recurso precede a paginação e qualquer consulta de detalhe. Uma sessão COLLABORATOR, por si só, não prova elegibilidade para ver ou assumir um trabalho.

| Operação | Rota candidata | Projeção ou critério |
|---|---|---|
| Listar disponíveis | `GET /works?assignee=unassigned&status=AVAILABLE` | Apenas trabalhos elegíveis com etapa disponível e sem responsável. A regra final de filas aguarda D26. |
| Listar atribuídos a mim | `GET /works?assignee=me` | Responsável resolvido da sessão; sem seletor de outro colaborador. |
| Detalhe técnico | `GET /works/{workId}` | UUIDs, tipo e revisão. Dados clínicos não são devolvidos. |
| Etapas | `GET /works/{workId}/stages` | Snapshots ordenados do trabalho autorizado. |
| Execuções | `GET /works/{workId}/executions` | Estado, revisão, responsável e datas emitidas pelo servidor. |
| Histórico | `GET /works/{workId}/events` | Eventos paginados com ator, execução, operação, data e motivos no alvo isolado. |
| Comandos | `POST /works/{workId}/execution-commands` | `executionId`, `expectedRevision`, `action` e campos específicos. Idempotência continua pendente em D13. |

As filas usam `{"data":[...],"page":{"limit":20,"nextCursor":null,"hasMore":false}}`; `cursor` é um offset decimal. Cada item identifica o trabalho, tipo, etapa/execução, estado e revisão, sem contactos ou nomes de pacientes.

| Comando | Precondição para validação com produção | Efeito candidato |
|---|---|---|
| `CLAIM` | `AVAILABLE`, sem responsável, colaborador elegível | Atribui ao utilizador da sessão e gera evento. |
| `START` | `AVAILABLE`, atribuída ao próprio | Abre execução, regista `startedAt` e evento. |
| `PAUSE` | `IN_PROGRESS`, responsável da sessão, `reason` com conteúdo | Regista pausa e justificação. |
| `RESUME` | `PAUSED`, responsável da sessão e uma pausa em aberto | Fecha a pausa e mantém o início original e a justificação. |
| `COMPLETE` | `IN_PROGRESS`, responsável da sessão e indicação explícita da sucessora ou do fim | Conclui a execução atual e disponibiliza apenas a sucessora validada. `nextAssigneeId` é opcional. |
| `FORWARD` | `AVAILABLE`, atribuída ao próprio, destinatário ativo e elegível e `reason` com conteúdo | Altera o responsável e regista o evento. |

Exemplo candidato de conclusão com sucessora explícita e sem atribuição. O nome `nextStageId` e a representação do fim do fluxo continuam sujeitos a D24.

```json
{
  "action": "COMPLETE",
  "executionId": "55555555-5555-4555-8555-555555555555",
  "expectedRevision": 7,
  "nextStageId": "66666666-6666-4666-8666-666666666666"
}
```

A resposta bem-sucedida devolve as revisões, execução atualizada, sucessora quando existir e UUIDs dos eventos. Motivo vazio resulta em `422 VALIDATION_ERROR`; transição inválida, sucessora inesperada ou revisão desatualizada resultam em `409`. Recursos fora do âmbito autorizado respondem `404`. A conclusão exige `nextStageId` igual à sucessora sequencial esperada, ou explicitamente `null` no fim; nunca completa etapas seguintes em lote.

## Proposta estrutural e dependências

`PI4-Database/proposals/2026-12-02-operational-executions.sql` continua pendente e não foi alterada nem aplicada em ambientes partilhados. O runner de aceitação aplica-a apenas num cluster descartável local, depois de instalar `001/002`. Uma extensão separada `scripts/operational-workflow-isolated-test.sql` acrescenta elegibilidade explícita e motivos de encaminhamento para o ensaio; também não é migration nem aprovação de modelo.

No alvo isolado, a API bloqueia trabalho, workflow e execuções em ordem estável; revalida elegibilidade, acesso, estado, revisão e destinatário; e grava execução, pausa, sucessora e eventos na mesma transação. O ensaio verifica disputa concorrente de `CLAIM` e rollback quando o evento falha. Ator e datas vêm da sessão e do PostgreSQL. Não foram criados grants nem rotinas em bases partilhadas.

- A equipa de encomendas e produção precisa de fornecer a aceitação e os estados que autorizam execução (D03), bem como as regras de cancelamento (D06).
- Cliente e produção precisam de aprovar elegibilidade, encaminhamento e filas (D04/D26), além da representação da sucessora e do fim (D24).
- API, Web e Mobile precisam de acordar a política de revisão e idempotência (D13). O catálogo continua responsável por publicar as etapas que se copiam no trabalho.
- As equipas de clínicas, pacientes e catálogo precisam de confirmar os campos técnicos autorizados e as referências persistentes. Identificadores clínicos, próximas consultas e notas de submissão são dependências de D20/D22/D23/D25.

## Integração Flutter

O `ApiProductionRepository` consome capacidades, filas, detalhe, snapshots, execuções, histórico e comandos usando o token Bearer real. O workspace apresenta trabalhos atribuídos/disponíveis, timeline e histórico; disponibiliza assumir, iniciar, pausar com justificação, retomar, concluir com sucessora explícita e encaminhar com destinatário/motivo. Após cada operação recarrega detalhe e filas; em `409` recarrega o estado atual e em `401` invalida a sessão. O caminho de demonstração local não é usado pela sessão autenticada normal.

## Verificação

`.\.venv\Scripts\python.exe scripts\test-operational-postgres.py` cria um cluster PostgreSQL 18 novo, de loopback, instala as migrations 001–010, corre primeiro os oito cenários de regressão e só então aplica a proposta e a extensão de teste. A aceitação inclui concorrência, transições inválidas, pausa vazia, revogação, ausência de elegibilidade, rollback e histórico. Os testes Flutter usam respostas HTTP sintéticas e verificam a jornada, validação do motivo e reabertura com estado concluído.

Isto valida uma alternativa técnica isolada; não aprova D03/D04/D06/D13/D24/D26 nem habilita a Neon. Permanecem pendentes: modelo real de elegibilidade e aceitação, estados/cancelamento, regra de sucessão/fim, idempotência e projeção autorizada pelos responsáveis de catálogo, encomendas e dados clínicos.
