# Run the project's Python with its native DLL directories on the process PATH.
# The default matches this checkout's documented Anaconda installation.
[CmdletBinding(PositionalBinding = $false)]
param(
    [string]$PythonExecutable = 'F:\Anaconda3\python.exe',
    [Parameter(Position = 0, ValueFromRemainingArguments = $true)]
    [string[]]$PythonArguments
)

$ErrorActionPreference = 'Stop'
$resolvedPython = (Resolve-Path -LiteralPath $PythonExecutable).ProviderPath
$pythonRoot = Split-Path -Parent $resolvedPython
[string[]]$dllDirectories = @(
    $pythonRoot
    (Join-Path $pythonRoot 'Library\bin')
    (Join-Path $pythonRoot 'DLLs')
) | Where-Object { Test-Path -LiteralPath $_ -PathType Container }

$originalPath = $env:PATH
try {
    # This Conda Python build resolves SQLite using PATH. add_dll_directory
    # alone does not fix imports when launched outside an activated environment.
    $env:PATH = ($dllDirectories + @($originalPath)) -join [IO.Path]::PathSeparator
    & $resolvedPython @PythonArguments
    $pythonExitCode = $LASTEXITCODE
}
finally {
    $env:PATH = $originalPath
}
exit $pythonExitCode
