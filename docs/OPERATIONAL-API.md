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

Prefixo `/api/v1`. As respostas usam `Cache-Control: no-store`. Nenhuma destas rotas escreve dados.

| Rota | Autorização | Resposta `200` |
|---|---|---|
| `GET /works/capabilities` | Bearer móvel de uma sessão ativa COLLABORATOR, sem cookie Web | `data.available` e `data.reasonCode` |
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

## Contrato de produção para revisão

As rotas seguintes são candidatas para o colaborador com Bearer móvel. A autorização de recurso precede a paginação e qualquer consulta de detalhe. Uma sessão COLLABORATOR, por si só, não prova elegibilidade para ver ou assumir um trabalho.

| Operação | Rota candidata | Projeção ou critério |
|---|---|---|
| Listar disponíveis | `GET /works?assignee=unassigned&status=AVAILABLE` | Apenas trabalhos elegíveis com etapa disponível e sem responsável. Filtros e âmbito finais em D26. |
| Listar atribuídos a mim | `GET /works?assignee=me` | Responsável resolvido a partir da sessão. Sem seletor de outro colaborador. |
| Detalhe técnico | `GET /works/{workId}` | UUIDs, tipo, revisão e contexto técnico mínimo do recurso autorizado. Dados do paciente e da clínica dependem do contrato de projeção. |
| Etapas | `GET /works/{workId}/stages` | Snapshots ordenados do trabalho autorizado. |
| Execuções | `GET /works/{workId}/executions` | Execução ligada a cada snapshot com estados, revisões, UUID do responsável e datas emitidas pelo servidor. |
| Histórico | `GET /works/{workId}/events` | Eventos paginados e autorizados com ator, execução, operação e data. Justificações visíveis só no âmbito a validar. |
| Comandos | `POST /works/{workId}/execution-commands` | `executionId`, `expectedRevision`, `action` e campos específicos. `Idempotency-Key` e política de repetição em D13. |

Para as filas, o formato candidato é `{"data":[...],"page":{"limit":20,"nextCursor":null,"hasMore":false}}`. Cada item identifica o trabalho, tipo, execução atual, estado e revisão, sem incluir contactos ou nomes de pacientes por omissão.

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

A resposta candidata a um comando bem-sucedido devolve as novas revisões, a execução atualizada, a sucessora quando existir e o UUID do evento. Um comando com motivo vazio é candidato a `422 VALIDATION_ERROR`. Estado incompatível ou revisão desatualizada são candidatos a `409 INVALID_TRANSITION` ou `409 STALE_REVISION`. Um recurso fora do âmbito autorizado é candidato a `404`. A escolha nunca autoriza saltar etapas ou completar as restantes em lote.

## Proposta estrutural e dependências

`PI4-Database/proposals/2026-12-02-operational-executions.sql` é uma proposta separada e ainda não aplicada. Acrescenta ativação explícita do fluxo, execução por snapshot, pausas e eventos append-only com UUIDs e datas do PostgreSQL. A FK composta mantém trabalho e etapa coerentes. Índices parciais limitam o desenho candidato a uma etapa ativa por trabalho e uma pausa aberta por execução. A proposta não ativa trabalhos históricos nem presume aceitação a partir da existência do registo.

A implementação de escrita deverá bloquear encomenda, trabalho e execuções numa ordem consistente e revalidar aceitação, pertença, revisão e destinatário dentro da transação. A mudança de estado, a pausa, a disponibilização da sucessora e o evento devem ter o mesmo commit. Só um pedido concorrente pode assumir a etapa. Campos de ator e data não são aceites do cliente. Esta camada aguarda a aprovação da proposta e dos grants operacionais próprios.

- A equipa de encomendas e produção precisa de fornecer a aceitação e os estados que autorizam execução (D03), bem como as regras de cancelamento (D06).
- Cliente e produção precisam de aprovar elegibilidade, encaminhamento e filas (D04/D26), além da representação da sucessora e do fim (D24).
- API, Web e Mobile precisam de acordar a política de revisão e idempotência (D13). O catálogo continua responsável por publicar as etapas que se copiam no trabalho.
- As equipas de clínicas, pacientes e catálogo precisam de confirmar os campos técnicos autorizados e as referências persistentes. Identificadores clínicos, próximas consultas e notas de submissão são dependências de D20/D22/D23/D25.

## Próximos passos Flutter

Adicionar um `ProductionRepository` e DTOs para capacidade, resumo, detalhe, execução e evento em `lib/features/production`. O repositório partilha a base HTTP da API e recebe o token de `AuthSession`. O `_ApiWorkspace` consulta `/works/capabilities` e identifica produção indisponível, erro de rede e fila vazia como estados diferentes. Enquanto `available=false`, os controlos de mutação ficam indisponíveis.

Depois da ativação, ligar `WorksPage` às duas filas, `WorkDetailPage` ao detalhe e ao histórico e `ExecutionPage`/`ProductionSheet` aos comandos. Depois de `409`, recarregar o trabalho e apresentar a revisão atual. Depois de `401`, invalidar a sessão e a informação privada em cache. O estado mostrado acompanha a resposta do servidor e as datas reais.

## Verificação

`manage.py check` passou com `PI4_DB_TARGET=test` e a suite Django terminou com 75 testes aprovados. `scripts/test-operational-postgres.py` passou os oito cenários operacionais num cluster PostgreSQL 18 novo e loopback com apenas 001/002. Verificou login móvel, revogação, papéis, inexistência de trabalho, persistência de snapshots, isolamento de dados internos e recusa de mutações.

Disponibilidade e atribuição reais, assunção concorrente, início, pausa com ou sem justificação, retoma, conclusão, sucessão e histórico de execução são cenários de aceitação da fase estrutural. A validação destes casos depende da implementação das transações e de um schema autorizado.
