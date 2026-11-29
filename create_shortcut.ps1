# Read, write, or remove a Hydra .lnk. The Python planner decides which.
#   powershell -NoProfile -ExecutionPolicy Bypass -File create_shortcut.ps1 -Mode dump -OutFile out.json
#   ... -Mode write -LinkPath ... -TargetPath ... -WorkingDirectory ... -IconLocation ...
#   ... -Mode remove -LinkPath ...
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('dump', 'write', 'remove')]
    [string]$Mode,
    [string]$OutFile = '',
    [string]$LinkPath = '',
    [string]$TargetPath = '',
    [string]$WorkingDirectory = '',
    [string]$IconLocation = '',
    [string]$Description = 'HYDRA Trading Agent and Dashboard'
)
$ErrorActionPreference = 'Stop'

function Get-ShortcutDirs {
    $dirs = New-Object System.Collections.Generic.List[string]
    foreach ($name in @('Desktop', 'CommonDesktopDirectory', 'Startup', 'Programs', 'CommonPrograms')) {
        $path = [Environment]::GetFolderPath($name)
        if ($path -and (Test-Path -LiteralPath $path)) {
            if (-not $dirs.Contains($path)) { $dirs.Add($path) }
        }
    }
    $pinned = Join-Path $env:APPDATA 'Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar'
    if (Test-Path -LiteralPath $pinned) { $dirs.Add($pinned) }
    return $dirs
}

if ($Mode -eq 'dump') {
    if (-not $OutFile) { throw 'dump requires -OutFile' }
    $desktop = [Environment]::GetFolderPath('Desktop')
    $shell = New-Object -ComObject WScript.Shell
    $rows = @()
    foreach ($dir in (Get-ShortcutDirs)) {
        $links = @(Get-ChildItem -LiteralPath $dir -Filter '*.lnk' -Recurse -ErrorAction SilentlyContinue)
        foreach ($link in $links) {
            try {
                $item = $shell.CreateShortcut($link.FullName)
            } catch {
                continue
            }
            $rows += [ordered]@{
                path = $link.FullName
                name = $link.Name
                target = [string]$item.TargetPath
                args = [string]$item.Arguments
                workdir = [string]$item.WorkingDirectory
                icon = [string]$item.IconLocation
                description = [string]$item.Description
            }
        }
    }
    $payload = [ordered]@{
        desktop = $desktop
        shortcuts = @($rows)
    }
    $json = $payload | ConvertTo-Json -Depth 5 -Compress
    [System.IO.File]::WriteAllText($OutFile, $json, (New-Object System.Text.UTF8Encoding $false))
    exit 0
}

if (-not $LinkPath) { throw "$Mode requires -LinkPath" }
if ([System.IO.Path]::GetExtension($LinkPath) -ne '.lnk') {
    throw "refusing to $Mode a non-shortcut: $LinkPath"
}

if ($Mode -eq 'remove') {
    if (Test-Path -LiteralPath $LinkPath) {
        Remove-Item -LiteralPath $LinkPath -Force
    }
    exit 0
}

if (-not $TargetPath) { throw 'write requires -TargetPath' }
$parent = Split-Path -Parent $LinkPath
if (-not (Test-Path -LiteralPath $parent)) { throw "shortcut folder missing: $parent" }
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($LinkPath)
$shortcut.TargetPath = $TargetPath
$shortcut.WorkingDirectory = $WorkingDirectory
$shortcut.IconLocation = $IconLocation
$shortcut.Description = $Description
$shortcut.WindowStyle = 1
$shortcut.Save()
exit 0
