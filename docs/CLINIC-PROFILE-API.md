# API móvel do perfil Clínica

A app Clínica usa as rotas de médicos e as coleções de [DB-05](API-V1.md) em `/api/v1/patients` e `/api/v1/orders`. Cada referência histórica de paciente corresponde a uma encomenda. Se `GET /api/v1/operations/capabilities` permitir patientRecords, a app também consulta `/api/v1/patient-records?active=true` e `/api/v1/orders?patientId={id}`. O detalhe da encomenda mostra o nome de cada trabalho sem etapas ou informação interna. As rotas móveis anteriores descritas abaixo mantêm o agrupamento por nome por compatibilidade.

## Estado implementado

O perfil móvel `CLINIC` pode agora:

- iniciar sessão com Bearer móvel;
- listar e pesquisar médicos associados à sua clínica;
- consultar o detalhe de um médico associado;
- listar e pesquisar a projeção de pacientes derivada das encomendas;
- consultar o detalhe e os últimos 100 pedidos de um paciente.

O acesso é sempre limitado pela membership de clínica da sessão. Não existem parâmetros para selecionar outra clínica.

## Rotas

Prefixo `/api/v1/mobile/clinic`.

| Método | Rota | Resposta |
|---|---|---|
| `GET` | `/doctors?q=...` | Médicos associados à clínica |
| `GET` | `/doctors/{doctorId}` | Detalhe de médico associado |
| `GET` | `/patients?q=...` | Pacientes derivados de encomendas da clínica |
| `GET` | `/patients/{patientId}` | Detalhe derivado de encomendas da clínica |
| `GET` | `/odontogram` | `501 NOT_CONFIGURED` antes da migration `014`; após `014` aceita `?patientId=...`, `?workId=...` ou lista odontogramas da clínica |

## Pacientes

Não existe uma tabela persistida de pacientes no schema. Os pacientes são agrupados a partir de `orders.patient_name` para cada clínica.

O identificador devolvido é determinístico para o par clínica/nome, mas não é uma identidade persistida de paciente. Alterações de nome não devem ser interpretadas como alteração de um registo único existente.

O detalhe devolve apenas nomes de médicos e datas presentes nas encomendas. Não expõe dados internos de produção.

## Estados HTTP

| Estado | Significado |
|---|---|
| `200` | Consulta realizada |
| `401 UNAUTHENTICATED` | Bearer ausente, inválido ou expirado |
| `403 FORBIDDEN` | Perfil não é Clínica ou não tem membership |
| `404 NOT_FOUND` | Médico ou paciente fora da clínica |
| `422 VALIDATION_ERROR` | Pesquisa com mais de 200 caracteres |
| `501 NOT_CONFIGURED` | Funcionalidade sem entidade persistida no schema |

## Dependências pendentes

Para completar o fluxo funcional total são necessárias migrations aprovadas no repositório de base de dados:

- tabela persistida de pacientes;
- relação entre paciente, clínica e encomendas;
- registo e edição de pacientes;
- odontograma e estados por dente;
- autorização e validação dos campos clínicos;
- datas, notas e histórico autorizados.

Não foram criados dados demonstrativos nestas funcionalidades. Os testes usam dados sintéticos em SQLite e PostgreSQL isolados.
