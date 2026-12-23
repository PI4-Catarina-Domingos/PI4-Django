# Aggregated local validation for the four active PI4 repositories.
# Uses only disposable loopback PostgreSQL 18 and synthetic data. Never targets Neon or production.
param(
  [switch]$IncludeChromium,
  [switch]$IncludeFlutter
)

$ErrorActionPreference = 'Stop'
$djangoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$githubRoot = (Resolve-Path (Join-Path $djangoRoot '..')).Path
$dbRoot = Join-Path $githubRoot 'PI4-Database'
$webRoot = Join-Path $githubRoot 'PI4-Web'
$mobileRoot = Join-Path $githubRoot 'PI4-Mobile-Clinica\mobile_colaborador'
$python = Join-Path $djangoRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { $python = 'python' }

function Run-Step([string]$Label, [scriptblock]$Action) {
  Write-Host "`n=== $Label ===" -ForegroundColor Cyan
  & $Action
  if ($LASTEXITCODE -ne 0) {
    throw "Step failed ($LASTEXITCODE): $Label"
  }
}

Run-Step 'PI4-Database: migrate & 014 unit tests' {
  Push-Location $dbRoot
  try { npm.cmd test } finally { Pop-Location }
}

Run-Step 'PI4-Django: pip check & unit tests (release + odontogram guard)' {
  Push-Location $djangoRoot
  try {
    & $python -m pip check
    if ($LASTEXITCODE -ne 0) { return }
    & $python manage.py test apps.core.test_release api.v1.test_odontogram --verbosity=1
  } finally { Pop-Location }
}

Run-Step 'PI4-Django + PG18 + Web contract (001-016, rollback, guard, isolation, CMS, backup/restore)' {
  Push-Location $djangoRoot
  try {
    $argsList = @('scripts/test-core-postgres.py', '--final', '--web')
    if ($IncludeChromium) { $argsList += '--chromium' }
    & $python @argsList
  } finally { Pop-Location }
}

Run-Step 'PI4-Web: TypeScript, build, CMS, SEO, private nav, brand & odontogram UI' {
  Push-Location $webRoot
  try {
    npx.cmd tsc --noEmit
    if ($LASTEXITCODE -ne 0) { return }
    npm.cmd run build
    if ($LASTEXITCODE -ne 0) { return }
    node test/website.mjs
    if ($LASTEXITCODE -ne 0) { return }
    node test/website-seo.mjs
    if ($LASTEXITCODE -ne 0) { return }
    node test/private-navigation.mjs
    if ($LASTEXITCODE -ne 0) { return }
    node --experimental-transform-types test/patients-odontogram.mjs
    if ($LASTEXITCODE -ne 0) { return }
    node src/website/brand/generate.mjs
  } finally { Pop-Location }
}

if ($IncludeFlutter) {
  Run-Step 'PI4-Mobile-Clinica: flutter analyze & full test suite' {
    Push-Location $mobileRoot
    try {
      flutter analyze --no-pub
      if ($LASTEXITCODE -ne 0) { return }
      flutter test --no-pub
    } finally { Pop-Location }
  }
}

Write-Host "`nTEST-FINAL PASSED" -ForegroundColor Green
