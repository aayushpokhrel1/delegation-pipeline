# Installs the `delegate` launcher into ~/.claude/bin and seeds config (Windows).
# Run from PowerShell:  ./install.ps1
$ErrorActionPreference = "Stop"

$RepoDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$ClaudeDir = Join-Path $HOME ".claude"
$BinDir    = Join-Path $ClaudeDir "bin"
$CmdDir    = Join-Path $ClaudeDir "commands"
$Config    = Join-Path $ClaudeDir "delegate.config.json"

# Find a Python 3 interpreter.
$Py = $null
foreach ($c in @("python", "python3", "py")) {
    $cmd = Get-Command $c -ErrorAction SilentlyContinue
    if ($cmd) {
        $ok = & $c -c "import sys; print(sys.version_info[0])" 2>$null
        if ($ok -eq "3") { $Py = $c; break }
    }
}
if (-not $Py) { Write-Error "No Python 3 found on PATH. Install Python 3.8+ first."; exit 1 }

New-Item -ItemType Directory -Force -Path $BinDir | Out-Null

# Bash launcher (the Claude Code Bash tool uses Git Bash, so this is the one it calls).
$RepoPosix = ($RepoDir -replace '\\','/')
$Launcher  = Join-Path $BinDir "delegate"
$bash = "#!/usr/bin/env bash`nexec `"$Py`" `"$RepoPosix/delegate.py`" `"`$@`"`n"
Set-Content -Path $Launcher -Value $bash -Encoding utf8 -NoNewline

# Convenience wrappers for calling from PowerShell / cmd directly.
$Ps1 = Join-Path $BinDir "delegate.ps1"
Set-Content -Path $Ps1 -Value "& `"$Py`" `"$RepoDir\delegate.py`" `$args`n" -Encoding utf8
$Cmd = Join-Path $BinDir "delegate.cmd"
Set-Content -Path $Cmd -Value "@echo off`r`n`"$Py`" `"$RepoDir\delegate.py`" %*`r`n" -Encoding utf8

Write-Host "installed launcher -> $Launcher (+ .ps1 / .cmd)"

if (-not (Test-Path $Config)) {
    Copy-Item (Join-Path $RepoDir "config.example.json") $Config
    Write-Host "seeded config      -> $Config"
} else {
    Write-Host "config exists      -> $Config (left unchanged)"
}

# Slash commands and skills ship with the plugin, not this installer, so they are not
# copied here (that would duplicate the plugin's commands). Install the plugin for
# /delegate + /orchestrate and the delegate/orchestrate skills. claude-code-stack sets
# CLAUDE_CODE_STACK and installs the plugin itself right after this script, so the
# instructions would only tell its users to do what is about to happen.
if (-not $env:CLAUDE_CODE_STACK) {
    Write-Host ""
    Write-Host "For the /delegate + /orchestrate commands and skills, install the plugin:"
    Write-Host "  claude plugin marketplace add aayushpokhrel1/delegation-pipeline"
    Write-Host "  claude plugin install delegation-pipeline"
}

# Post-commit hook that reinstalls the plugin when skills/ commands/ .claude-plugin/
# change, so an edited skill cannot keep serving its old text. The hook itself
# no-ops unless this checkout is the plugin's marketplace source, so installing it
# on a machine that uses the GitHub marketplace is harmless.
$HookSrc = Join-Path $RepoDir "scripts\post-commit-refresh-plugin.sh"
$GitDir  = (& git -C $RepoDir rev-parse --git-dir 2>$null)
if ($LASTEXITCODE -eq 0 -and $GitDir -and (Test-Path $HookSrc)) {
    if (-not [System.IO.Path]::IsPathRooted($GitDir)) { $GitDir = Join-Path $RepoDir $GitDir }
    $HookDir = Join-Path $GitDir "hooks"
    New-Item -ItemType Directory -Force $HookDir | Out-Null
    $HookDst = Join-Path $HookDir "post-commit"
    $mine = $true
    if (Test-Path $HookDst) {
        $mine = (Select-String -Path $HookDst -Pattern "post-commit-refresh-plugin" -Quiet)
    }
    if ($mine) {
        Copy-Item $HookSrc $HookDst -Force
        Write-Host "installed post-commit hook -> refreshes the plugin when skills/ commands/ .claude-plugin/ change"
    } else {
        Write-Host "Note: $HookDst exists and is not ours; left alone."
        Write-Host "      To auto-refresh the installed plugin, chain in: $HookSrc"
    }
}

Write-Host ""
Write-Host "Done. Test it:"
Write-Host "  & `"$Cmd`" free `"list the files here and summarize the project`""
Write-Host ""
Write-Host "For deepseek/kimi/nvidia/openrouter, set keys (env vars or edit $Config):"
Write-Host '  setx DEEPSEEK_API_KEY sk-...'
Write-Host '  setx MOONSHOT_API_KEY sk-...'
Write-Host '  setx NVIDIA_API_KEY nvapi-...'
Write-Host '  setx OPENROUTER_API_KEY sk-or-...   # https://openrouter.ai/keys'
Write-Host "For the free backend, run OmniRoute in another terminal:  npx omniroute"
