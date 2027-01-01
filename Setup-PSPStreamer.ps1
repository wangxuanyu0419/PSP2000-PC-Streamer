# Creates or updates the local .venv for PSP2000 PC Streamer on Windows.
# Uses uv if available, otherwise standard Python 3.11-3.13 venv.
$ErrorActionPreference = 'Stop'
$venv = Join-Path $PSScriptRoot '.venv'
$py = Join-Path $venv 'Scripts\python.exe'
$req = Join-Path $PSScriptRoot 'pc_streamer\requirements.txt'

if (Get-Command uv -ErrorAction SilentlyContinue) {
    if (-not (Test-Path $py)) {
        uv venv $venv --python 3.12
    }
    uv pip install --python $py -r $req
} else {
    if (-not (Test-Path $py)) {
        python -m venv $venv
    }
    & $py -m pip install --disable-pip-version-check -r $req
}
