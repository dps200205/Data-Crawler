# Windows entry point. Set DESIGN_REFS_PYTHON to select a particular environment.
$candidates = @(
    $env:DESIGN_REFS_PYTHON
    (Join-Path $env:USERPROFILE '.workbuddy/binaries/python/envs/default/Scripts/python.exe')
    (Join-Path $env:USERPROFILE '.cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe')
)
$normal = Get-Command python.exe -ErrorAction SilentlyContinue
if ($normal -and $normal.Source -notlike '*\WindowsApps\*') { $candidates += $normal.Source }
foreach ($candidate in $candidates) {
    if (-not $candidate -or -not (Test-Path -LiteralPath $candidate -PathType Leaf)) { continue }
    & $candidate -B -X utf8 -c 'import PIL, numpy, sys; sys.exit(sys.version_info < (3, 10))' 2>$null
    if ($LASTEXITCODE -ne 0) { continue }
    & $candidate -B -X utf8 (Join-Path $PSScriptRoot 'refs.py') @args
    exit $LASTEXITCODE
}
throw 'Set DESIGN_REFS_PYTHON to Python 3.10+ with Pillow and NumPy. The optional --render mode also uses Playwright with Chromium or Edge.'

