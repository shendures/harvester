# DB의 활성 블루프린트(tb_blueprint, active=True)로 harvest/config/request_info.json을 재생성한다 (Windows PowerShell 전용).
# 주의: 기존 request_info.json을 덮어쓰므로 저장된 collect_settings 등 GUI 설정이 사라진다.
#       통계 이력도 초기화한다(*.reset으로 1세대 보관). 앱을 끄고 실행해야 옛 이력이 다시 저장되지 않는다.
#
# 사용법:
#   .\scripts\create-request-info.ps1
#   cmd에서는: powershell -NoProfile -ExecutionPolicy Bypass -File scripts\create-request-info.ps1
#   (어느 폴더에서 실행해도 저장소 루트를 기준으로 동작합니다)
#
# 인터프리터 탐색 순서: .venv → .venv-win → PATH의 python. 실행 가능한지는 --version으로 확인합니다.

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path $PSScriptRoot -Parent
# harvest 패키지는 저장소 루트에서 -m으로 실행해야 import된다.
Set-Location $repoRoot

function Test-Python([string]$exe) {
    try {
        & $exe --version *> $null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    }
}

$python = $null
foreach ($venvName in @(".venv", ".venv-win")) {
    $candidate = Join-Path $repoRoot "$venvName\Scripts\python.exe"
    if ((Test-Path $candidate) -and (Test-Python $candidate)) {
        $python = $candidate
        break
    }
}
if (-not $python -and (Get-Command python -ErrorAction SilentlyContinue) -and (Test-Python "python")) {
    $python = "python"
}
if (-not $python) {
    Write-Host "[오류] 실행 가능한 Python을 찾지 못했습니다."
    Write-Host "  $repoRoot\.venv\Scripts\python.exe 또는 PATH의 python을 준비한 뒤 다시 실행하세요."
    exit 1
}

Write-Host "[정보] 인터프리터: $python"
& $python -m harvest.config.create_request_info @args
exit $LASTEXITCODE
