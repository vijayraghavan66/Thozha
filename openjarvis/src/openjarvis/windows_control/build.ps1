param([string]$OutputDirectory = (Join-Path $PSScriptRoot 'build'))
$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT') { throw 'This helper must be built on Windows.' }
$framework = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319'
$compiler = Join-Path $framework 'csc.exe'
if (-not (Test-Path -LiteralPath $compiler -PathType Leaf)) {
    throw 'The 64-bit .NET Framework 4 compiler is unavailable.'
}
$references = @(
    (Join-Path $framework 'System.dll'),
    (Join-Path $framework 'System.Core.dll'),
    (Join-Path $framework 'System.Drawing.dll'),
    (Join-Path $framework 'System.Windows.Forms.dll'),
    (Join-Path $framework 'System.Web.Extensions.dll'),
    (Join-Path $framework 'WPF\WindowsBase.dll'),
    (Join-Path $framework 'WPF\UIAutomationClient.dll'),
    (Join-Path $framework 'WPF\UIAutomationTypes.dll')
)
foreach ($reference in $references) {
    if (-not (Test-Path -LiteralPath $reference -PathType Leaf)) {
        throw "Required Windows framework assembly is unavailable: $reference"
    }
}
New-Item -ItemType Directory -Path $OutputDirectory -Force | Out-Null
$output = Join-Path (Resolve-Path -LiteralPath $OutputDirectory).Path 'Thozha.WindowsControl.exe'
$arguments = @('/nologo', '/target:exe', '/platform:x64', '/optimize+', '/codepage:65001', "/out:$output")
$arguments += "/win32manifest:$(Join-Path $PSScriptRoot 'WindowsControl.manifest')"
$arguments += $references | ForEach-Object { "/reference:$_" }
$arguments += Join-Path $PSScriptRoot 'WindowsControl.cs'
& $compiler @arguments
if ($LASTEXITCODE -ne 0) { throw 'Windows native helper compilation failed.' }
& $output --self-test
if ($LASTEXITCODE -ne 0) { throw 'Windows native helper deterministic self-test failed.' }
$fixture = Join-Path (Resolve-Path -LiteralPath $OutputDirectory).Path 'Thozha.WindowsFixture.exe'
$fixtureArguments = @('/nologo', '/target:winexe', '/platform:x64', '/optimize+', '/codepage:65001', "/out:$fixture")
$fixtureArguments += "/win32manifest:$(Join-Path $PSScriptRoot 'WindowsControl.manifest')"
$fixtureArguments += $references | ForEach-Object { "/reference:$_" }
$fixtureArguments += Join-Path $PSScriptRoot 'WindowsFixture.cs'
& $compiler @fixtureArguments
if ($LASTEXITCODE -ne 0) { throw 'Disposable Windows fixture compilation failed.' }
Write-Output "Built $output"
Write-Output "Built disposable fixture $fixture (not launched)"
