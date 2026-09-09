[CmdletBinding()]
param(
    [int]$Season = 2026,
    [ValidateSet('REG','POST')][string]$SeasonType = 'REG',
    [int]$Week = 1,
    [int]$Simulations = 20000,
    [string]$OdinRoot = "$env:USERPROFILE\.odin-lineforge-nfl",
    [string]$OddsJson = '',
    [string]$ScheduleJson = ''
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$Venv = Join-Path $OdinRoot '.venv'
$VenvPython = Join-Path $Venv 'Scripts\python.exe'

function Resolve-Python {
    foreach ($candidate in @('py','python','python3')) {
        $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
        if ($cmd) { return $cmd.Source }
    }
    throw 'Python 3.11+ was not found. Install Python 3.11+ and rerun this script.'
}

New-Item -ItemType Directory -Force -Path $OdinRoot | Out-Null
if (-not (Test-Path -LiteralPath $VenvPython)) {
    $Python = Resolve-Python
    if ((Split-Path -Leaf $Python) -ieq 'py.exe') {
        & $Python -3 -m venv $Venv
    } else {
        & $Python -m venv $Venv
    }
    if ($LASTEXITCODE -ne 0) { throw 'Failed to create ODIN virtual environment.' }
}

Write-Host 'Installing/updating ODIN NFL + free nflverse data adapter...' -ForegroundColor Cyan
# Project-relative equivalent: pip install -e .[data]
& $VenvPython -m pip install --disable-pip-version-check -e "${ProjectRoot}[data]"
if ($LASTEXITCODE -ne 0) { throw 'ODIN installation failed.' }

& $VenvPython -m odin_nfl --root $OdinRoot migrate
if ($LASTEXITCODE -ne 0) { throw 'ODIN database migration failed.' }

& $VenvPython -m odin_nfl --root $OdinRoot doctor
if ($LASTEXITCODE -ne 0) { throw 'ODIN doctor failed.' }

$Args = @('--root',$OdinRoot,'live-week','--season',"$Season",'--season-type',$SeasonType,'--week',"$Week",'--simulations',"$Simulations")
if (-not [string]::IsNullOrWhiteSpace($ScheduleJson)) {
    $Args += @('--schedule-json',(Resolve-Path -LiteralPath $ScheduleJson).Path)
}
if (-not [string]::IsNullOrWhiteSpace($OddsJson)) {
    $Args += @('--odds-json',(Resolve-Path -LiteralPath $OddsJson).Path)
} elseif (-not [string]::IsNullOrWhiteSpace($env:ODDS_API_KEY)) {
    Write-Host 'Market source: The Odds API via ODDS_API_KEY environment variable.' -ForegroundColor DarkGray
} else {
    Write-Host 'Market source: none. CORE forecasts will still run; pass -OddsJson or set ODDS_API_KEY for pricing/parlays.' -ForegroundColor Yellow
}

Write-Host "Running ODIN: $Season $SeasonType Week $Week" -ForegroundColor Green
& $VenvPython -m odin_nfl @Args
exit $LASTEXITCODE
