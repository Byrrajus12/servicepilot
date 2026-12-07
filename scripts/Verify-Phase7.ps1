[CmdletBinding()]
param(
    [switch]$ConnectedBrowser,
    [switch]$LiveModel,
    [switch]$SkipRegression,
    [switch]$SkipBrowser,
    [switch]$PublicBuild
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$stages = [ordered]@{}

function Skip-Check($Name, $Reason) {
    $stages[$Name] = [pscustomobject]@{ Stage = $Name; Result = 'Skipped'; Detail = $Reason }
    Write-Host "Skipping ${Name}: $Reason"
}

function Invoke-Check($Name, [scriptblock]$Command, [string[]]$Requires = @(), [string]$SkipReason) {
    if ($SkipReason) {
        Skip-Check $Name $SkipReason
        return
    }
    $blocked = @($Requires | Where-Object { $stages[$_].Result -ne 'Passed' })
    if ($blocked.Count) {
        Skip-Check $Name ('Prerequisites did not pass: ' + ($blocked -join ', '))
        return
    }

    Write-Host "Running $Name"
    $elapsed = [Diagnostics.Stopwatch]::StartNew()
    try {
        & $Command
        $code = $LASTEXITCODE
        $result = if ($code -eq 0) { 'Passed' } else { 'Failed' }
        $detail = "Exit $code"
    } catch {
        $result = 'Failed'
        $detail = $_.Exception.Message
    }
    $detail += " in $([math]::Round($elapsed.Elapsed.TotalSeconds, 1))s"
    $stages[$Name] = [pscustomobject]@{ Stage = $Name; Result = $result; Detail = $detail }
    Write-Host "$Name finished ($result, $detail)"
}

$root = Split-Path -Parent $PSScriptRoot
$regressionSkip = if ($SkipRegression) { 'Disabled by -SkipRegression.' }
$fixtureSkip = if ($SkipBrowser) { 'Disabled by -SkipBrowser.' } else { $regressionSkip }
$browserSkip = if ($SkipBrowser) { 'Disabled by -SkipBrowser.' }
    elseif (-not $ConnectedBrowser) { 'Enable with -ConnectedBrowser.' }
$workspaceSkip = if ($browserSkip) { $browserSkip }
    elseif (-not ($env:SERVICEPILOT_LIVE_USERNAME -and $env:SERVICEPILOT_LIVE_PASSWORD)) { 'Workspace test credentials are missing.' }
$modelSkip = if (-not $LiveModel) { 'Enable with -LiveModel.' }

Push-Location $root
try {
    Invoke-Check 'Docker engine' { docker version }
    Invoke-Check 'Compose configuration' { docker compose config --quiet }
    if ($PublicBuild) {
        $publicEnv = New-TemporaryFile
        try {
            @('DEMO_HOST=demo.example.com', 'POSTGRES_PASSWORD=verification-only', 'OPENAI_API_KEY=verification-only') |
                Set-Content -Encoding ascii -LiteralPath $publicEnv.FullName
            Invoke-Check 'Public Compose configuration' {
                docker compose --env-file $publicEnv.FullName -f compose.public.yml config --quiet
            }
            Invoke-Check 'Public Linux image build' {
                docker compose --env-file $publicEnv.FullName -f compose.public.yml build api web
            } -Requires 'Docker engine', 'Public Compose configuration'
        } finally {
            Remove-Item -LiteralPath $publicEnv.FullName
        }
    }
    Invoke-Check 'Database startup' { docker compose up -d --wait --wait-timeout 180 db } -Requires 'Docker engine', 'Compose configuration'
    Invoke-Check 'API and migrations startup' {
        docker compose up -d --build --wait --wait-timeout 180 api
    } -Requires 'Database startup'
    Invoke-Check 'Worker startup' {
        docker compose up -d --build --wait --wait-timeout 180 worker
    } -Requires 'API and migrations startup'
    Invoke-Check 'Migration status' { docker compose exec -T api alembic current } -Requires 'API and migrations startup'
    Invoke-Check 'API readiness' {
        curl.exe --fail --silent --show-error --retry 20 --retry-delay 1 --retry-connrefused http://127.0.0.1:8000/ready
    } -Requires 'API and migrations startup'
    Invoke-Check 'Worker health' {
        docker compose exec -T worker python -m servicepilot.worker --health
    } -Requires 'Worker startup'

    Invoke-Check 'PostgreSQL test image' { docker compose build tests } -Requires 'Docker engine', 'Compose configuration' -SkipReason $regressionSkip
    $postgresPrerequisites = 'Database startup', 'PostgreSQL test image'
    Invoke-Check 'Guided and lifecycle PostgreSQL regression' {
        docker compose run --rm -T tests sh -c 'python tests/create_database.py && exec python -m pytest -o cache_dir=/tmp/pytest-cache tests/test_guided.py tests/test_lifecycle.py'
    } -Requires $postgresPrerequisites -SkipReason $regressionSkip
    Invoke-Check 'Complete PostgreSQL regression' { docker compose run --rm -T tests } -Requires $postgresPrerequisites -SkipReason $regressionSkip

    Push-Location frontend
    try {
        Invoke-Check 'TypeScript' { pnpm typecheck } -SkipReason $regressionSkip
        Invoke-Check 'ESLint' { pnpm lint } -SkipReason $regressionSkip
        Invoke-Check 'Frontend component tests' { pnpm test } -SkipReason $regressionSkip
        Invoke-Check 'Production build' { pnpm build } -SkipReason $regressionSkip
        Invoke-Check 'Playwright Chromium' { pnpm exec playwright install chromium } -SkipReason $fixtureSkip

        $previousFixtureBuild = $env:SERVICEPILOT_FIXTURE_BUILD
        $previousGuidedLive = $env:SERVICEPILOT_GUIDED_LIVE
        $previousBrowserUrl = $env:SERVICEPILOT_BROWSER_URL
        $previousApiOrigin = $env:SERVICEPILOT_API_ORIGIN
        try {
            $env:SERVICEPILOT_FIXTURE_BUILD = '1'
            Invoke-Check 'Fixture-backed browser tests' {
                pnpm exec playwright test e2e/guided.spec.ts e2e/workspace.spec.ts e2e/lifecycle.spec.ts --workers=1 --output=../.tmp/phase7-fixture-playwright
            } -Requires 'Production build', 'Playwright Chromium' -SkipReason $fixtureSkip

            $env:SERVICEPILOT_GUIDED_LIVE = '1'
            $env:SERVICEPILOT_FIXTURE_BUILD = '0'
            $env:SERVICEPILOT_BROWSER_URL = $null
            $env:SERVICEPILOT_API_ORIGIN = 'http://127.0.0.1:8000'
            $browserPrerequisites = @('Migration status', 'API readiness')
            if (-not $SkipRegression) { $browserPrerequisites += 'Playwright Chromium' }
            Invoke-Check 'Connected guided browser walkthrough' {
                pnpm exec playwright test e2e/guided-live.spec.ts --workers=1 --trace off --output=../.tmp/phase7-guided-live-playwright
            } -Requires ($browserPrerequisites + 'Worker health') -SkipReason $browserSkip
            Invoke-Check 'Connected authenticated workspace browser test' {
                pnpm exec playwright test e2e/live.spec.ts --workers=1 --trace off --output=../.tmp/phase7-workspace-live-playwright
            } -Requires ($browserPrerequisites + 'Worker health') -SkipReason $workspaceSkip
        } finally {
            $env:SERVICEPILOT_GUIDED_LIVE = $previousGuidedLive
            $env:SERVICEPILOT_FIXTURE_BUILD = $previousFixtureBuild
            $env:SERVICEPILOT_BROWSER_URL = $previousBrowserUrl
            $env:SERVICEPILOT_API_ORIGIN = $previousApiOrigin
        }
    } finally {
        Pop-Location
    }

    Invoke-Check 'Local evaluator seed data' {
        docker compose exec -T api python -m servicepilot.seed
    } -Requires 'Migration status', 'API readiness' -SkipReason $modelSkip
    $previousEncoding = [Console]::OutputEncoding
    try {
        Invoke-Check 'Stop the normal worker' { docker compose stop worker } -Requires 'Local evaluator seed data' -SkipReason $modelSkip
        Invoke-Check 'Targeted live staff follow-up evaluation' {
            $report = Join-Path $root '.tmp/phase7-staff-followups.jsonl'
            New-Item -ItemType Directory -Force (Split-Path -Parent $report) | Out-Null
            [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
            docker compose run --rm -T --no-deps worker python -m servicepilot.staff.evaluate |
                Set-Content -Encoding utf8 -Path $report
            Write-Host "Staff follow-up report saved to $report"
        } -Requires 'Stop the normal worker' -SkipReason $modelSkip
        Invoke-Check '13-scenario live-model evaluation' {
            $report = Join-Path $root '.tmp/phase7-live.jsonl'
            New-Item -ItemType Directory -Force (Split-Path -Parent $report) | Out-Null
            [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
            docker compose run --rm -T --no-deps worker python -m servicepilot.lifecycle.evaluate |
                Set-Content -Encoding utf8 -Path $report
            Write-Host "Live-model report saved to $report"
        } -Requires 'Stop the normal worker' -SkipReason $modelSkip
    } finally {
        [Console]::OutputEncoding = $previousEncoding
        $restartSkip = if ($stages['Stop the normal worker'].Result -eq 'Skipped') { 'Worker stop was skipped.' }
        Invoke-Check 'Restart and verify the normal worker' {
            docker compose up -d --no-build --no-deps --wait --wait-timeout 90 worker
        } -SkipReason $restartSkip
    }
} catch {
    $stages['Verification runner'] = [pscustomobject]@{ Stage = 'Verification runner'; Result = 'Failed'; Detail = $_.Exception.Message }
} finally {
    Pop-Location
    $stages.Values | Format-Table -Wrap -AutoSize | Out-Host
}

if ($stages.Values.Result -contains 'Failed') { exit 1 }
exit 0
