# Staging & Release Checklist (`catarinadomingoslab`)

> **Estado:** Preparação local concluída. Nenhum recurso externo (Neon staging, Render, Vercel, Cloudflare R2) foi criado ou alterado por este repositório. URLs abaixo são propostas e carecem de verificação de disponibilidade.

## 1. Arquitetura proposta (staging)

| Componente | Serviço | Identificador / URL proposta |
| --- | --- | --- |
| Base de dados | Neon (PostgreSQL 18) | Branch isolada `staging`, base `neondb`, role mínima dedicada (`pi4_runtime_staging` ou equivalente verificada em `config/database.py`) |
| Backend API | Render (`render.yaml`) | `catarinadomingoslab-api.onrender.com` (`/api/health`) |
| Web / CMS / Backoffice / Portal | Vercel (`vercel.json`) | `catarinadomingoslab.vercel.app` (`/`, `/website`, `/admin`, `/clinic`) |
| Object Storage | Cloudflare R2 (`apps/core/storage.py`) | Dois buckets **disjuntos** (`private` para documentos clínicos, `site` para media públicos) com credenciais S3 independentes |
| Mobile Android (2 flavors) | Flutter (`mobile_colaborador/docs/RELEASE.md`) | `colaborador` (`.staging`) e `clinica` (`.clinica.staging`), versão `1.2.0+3` |
| CI | GitHub Actions | `ci.yml` em `PI4-Database`, `PI4-Django`, `PI4-Web` + `flutter.yml` em `PI4-Mobile` |

## 2. Lista única ordenada de ações manuais nos dashboards

1. **GitHub (revisão e CI)**
   - Rever os 4 PRs abertos (ver ordem de merge na secção 4).
   - Confirmar que todos os workflows de CI passam (`Database CI`, `Django API CI`, `Web & CMS CI`, `Flutter Android`).
2. **Neon (autorização obrigatória antes de executar)**
   - Confirmar autorização da equipa para aplicar `014_patient_details_odontogram.sql` na `development` (`br-icy-hall-bjuudymk`) seguindo `PI4-Database/docs/NEON-014-RECOVERY.md`.
   - Para `staging`, criar uma branch Neon **isolada** com dados sintéticos e role de privilégios mínimos (nunca `neondb_owner` em runtime).
   - Guardar `PI4_STAGING_DATABASE_URL` (ligação direta sem pooler, `sslmode=require`, `channel_binding=require`), `PI4_NEON_BRANCH_ID` e `PI4_APPROVED_STAGING_BRANCH`.
3. **Cloudflare R2**
   - Criar 2 buckets **distintos** e privados para escrita (`catarinadomingoslab-private-staging` e `catarinadomingoslab-site-staging`).
   - Emitir **2 pares de chaves API distintas** (uma por bucket, nunca partilhadas).
   - Anotar `PI4_R2_ENDPOINT` (`https://<account-id>.r2.cloudflarestorage.com` ou `.eu.r2.cloudflarestorage.com`), buckets, keys e secrets.
4. **Render (`render.yaml`)**
   - Criar o serviço web `catarinadomingoslab-api` apontando a `PI4-Django` (`autoDeployTrigger: off`).
   - Preencher todas as variáveis `sync: false` do `render.yaml` (`DJANGO_ALLOWED_HOSTS`, `DJANGO_CSRF_TRUSTED_ORIGINS`, `PI4_STAGING_DATABASE_URL`, `PI4_NEON_BRANCH_ID`, `PI4_APPROVED_STAGING_BRANCH`, `PI4_R2_*`).
   - Confirmar que `PI4_ODONTOGRAM_WRITES_ENABLED` permanece `"false"`.
   - Executar o primeiro deploy manual e validar `GET /api/health` e `GET /api/v1/odontogram/capabilities` (`odontogramWritesEnabled: false`).
5. **Vercel (`PI4-Web`)**
   - Ligar o projeto a `PI4-Web` (`catarinadomingoslab.vercel.app`, sujeito a disponibilidade).
   - Manter `PI4_PUBLIC_INDEX` desativado (`noindex, nofollow`) em Preview e Staging.
   - Ativar proteção de acesso de ambiente de teste na Vercel.
   - **Apenas depois** de a API Render responder em `/api/health`, substituir a rota provisória `503` em `vercel.json` pelo proxy/rewrite para `https://<render-host>/api/$1`.
6. **Flutter Android (staging)**
   - Gerar keystore de staging fora do Git e criar `android/key.properties` apenas na máquina de build.
   - Definir `PI4_STAGING_API_BASE_URL=https://<render-host>/api/v1` e executar `.\tool\build_android.ps1 -Environment staging`.
   - Verificar assinatura com `apksigner verify --print-certs` antes de instalar nos dispositivos de teste.

## 3. Segurança, privacidade e riscos residuais (PRIV-01 / SEC-01)

- **Escrita clínica do odontograma:** desativada por omissão (`PI4_ODONTOGRAM_WRITES_ENABLED=false`) no backend (`403 ODONTOGRAM_WRITES_DISABLED`), Web e Mobile.
- **Armazenamento:** `apps/core/storage.py` exige endpoint HTTPS R2 válido, buckets distintos, chaves distintas, nomes UUID opacos, `IfNoneMatch="*"`, validação de tamanho e SHA-256 antes de devolver stream, e bloqueia symlinks / path traversal no modo local.
- **Auditoria de acessos (`016_access_events.sql`):** regista apenas metadados (`actor_id`, `occurred_at`, `resource`, `resource_id`), nunca conteúdo clínico, texto de pesquisa ou nomes de ficheiros.
- **Riscos residuais documentados:**
  - `Pillow 13.0.0`: manter acompanhamento de advisories de segurança antes de produção.
  - `SECURE_HSTS_SECONDS=3600` e `PI4_PUBLIC_INDEX=false`: dependentes do domínio definitivo e validação final antes de produção.
  - **Conformidade legal RGPD:** não declarada como definitiva. Prazos de retenção, contratos de subcontratação (Neon, Render, Vercel, Cloudflare), base jurídica, contactos do responsável pelo tratamento e eventual AIPD/DPIA aguardam validação competente.

## 4. Ordem de merge recomendada entre os 4 PRs

1. **`PI4-Database`** (`feature/neon-014-and-cms-renumber`) — base do schema (`014` preservada + `015`/`016` renumeradas + gate Neon `014`).
2. **`PI4-Django`** (`feature/odonto-guard-integration`) — API + flag `PI4_ODONTOGRAM_WRITES_ENABLED` + `test-core-postgres.py` atualizado para `001`–`016`.
3. **`PI4-Web`** (`feature/odonto-guard-integration`) e **`PI4-Mobile`** (`feature/odonto-guard-integration`) — independentes entre si, ambos dependem do contrato `odontogramWritesEnabled` do `PI4-Django`.
