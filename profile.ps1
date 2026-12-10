function GS-GetRelativeSkillPath {
    param(
        [Parameter(Mandatory = $true)]
        [string]$RootPath,

        [Parameter(Mandatory = $true)]
        [string]$CurrentPath
    )

    $fullRootPath = [System.IO.Path]::GetFullPath($RootPath).TrimEnd('\', '/')
    $fullCurrentPath = [System.IO.Path]::GetFullPath($CurrentPath).TrimEnd('\', '/')

    if ($fullCurrentPath -eq $fullRootPath) {
        return "."
    }

    return $fullCurrentPath.Substring($fullRootPath.Length + 1)
}

function GS-GetSkillDirectoryPathsRecursive {
    param(
        [Parameter(Mandatory = $true)]
        [string]$RootPath,

        [Parameter(Mandatory = $true)]
        [string]$CurrentPath
    )

    $results = @()
    $skillFilePath = Join-Path -Path $CurrentPath -ChildPath "SKILL.md"
    if (Test-Path -LiteralPath $skillFilePath -PathType Leaf) {
        $results += @(GS-GetRelativeSkillPath -RootPath $RootPath -CurrentPath $CurrentPath)
    }

    foreach ($childDirectory in Get-ChildItem -LiteralPath $CurrentPath -Directory) {
        if ($childDirectory.Name -eq ".git") {
            continue
        }

        $results += @(GS-GetSkillDirectoryPathsRecursive -RootPath $RootPath -CurrentPath $childDirectory.FullName)
    }

    return $results
}

function GS-GetSkillDirectoryPaths {
    param(
        [Parameter(Mandatory = $true)]
        [string]$RootPath
    )

    if (!(Test-Path -LiteralPath $RootPath -PathType Container)) {
        return @()
    }

    return @(GS-GetSkillDirectoryPathsRecursive -RootPath $RootPath -CurrentPath $RootPath)
}

function GS-GetSkillSetDirectoryPaths {
    param(
        [Parameter(Mandatory = $true)]
        [string]$RootPath
    )

    if (!(Test-Path -LiteralPath $RootPath -PathType Container)) {
        return @()
    }

    $results = @()
    foreach ($childDirectory in Get-ChildItem -LiteralPath $RootPath -Directory) {
        if ($childDirectory.Name -eq ".git") {
            continue
        }

        $childSkillFilePath = Join-Path -Path $childDirectory.FullName -ChildPath "SKILL.md"
        if (Test-Path -LiteralPath $childSkillFilePath -PathType Leaf) {
            continue
        }

        $childSkillPaths = @(GS-GetSkillDirectoryPaths -RootPath $childDirectory.FullName)
        if ($childSkillPaths.Count -gt 1) {
            $results += @(GS-GetRelativeSkillPath -RootPath $RootPath -CurrentPath $childDirectory.FullName)
        }
    }

    return $results
}

function GS-GetSkillSelectionLines {
    param(
        [Parameter(Mandatory = $true)]
        [string]$RootPath
    )

    $results = @()
    foreach ($skillSetPath in (@(GS-GetSkillSetDirectoryPaths -RootPath $RootPath) | Sort-Object)) {
        $results += @("[set]`t$skillSetPath")
    }

    foreach ($skillPath in (@(GS-GetSkillDirectoryPaths -RootPath $RootPath) | Sort-Object)) {
        $results += @("[skill]`t$skillPath")
    }

    return $results
}

function GS-GetSkillSelectionPath {
    param(
        [Parameter(Mandatory = $true)]
        [string]$SelectionLine
    )

    $selectionParts = $SelectionLine -split "`t", 2
    if ($selectionParts.Count -ne 2) {
        return $null
    }

    return $selectionParts[1]
}

function GS-TestDirectoryLink {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Path
    )

    if (!(Test-Path -LiteralPath $Path)) {
        return $false
    }

    $item = Get-Item -LiteralPath $Path -Force
    return ($item.PSIsContainer -and (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0))
}

function GS-InstallWslSkillDirectory {
    param(
        [string]$Distribution,
        [string]$SourcePath,
        [string]$DestinationFolder,
        [string]$Mode
    )

    $wsl = Get-Command -Name wsl.exe -CommandType Application -TotalCount 1 -ErrorAction Stop
    $installScript = @'
set -eu
source=$(wslpath -au -- "$1")
destination=$(wslpath -au -- "$2")

if [ ! -d "$source" ]; then
    printf 'Source directory is unavailable in WSL: %s\n' "$source" >&2
    exit 1
fi

mkdir -p -- "$(dirname -- "$destination")"
if [ "$3" = Copy ]; then
    if [ -L "$destination" ]; then
        rm -- "$destination"
    fi
    cp -HRT -- "$source" "$destination"
else
    if [ -e "$destination" ] && [ ! -L "$destination" ]; then
        printf 'Destination already exists and is not a link: %s. Remove it manually or run getskill -c to copy/merge.\n' "$destination" >&2
        exit 1
    fi
    ln -sfnT -- "$source" "$destination"
fi
'@

    # The final comment absorbs the CRLF appended by Windows PowerShell.
    $installScript = $installScript.Replace("`r`n", "`n") + "`n#"
    $ErrorActionPreference = 'Continue'
    $PSNativeCommandUseErrorActionPreference = $false
    $output = $installScript | & $wsl --distribution $Distribution --cd / --exec /bin/sh -s -- $SourcePath $DestinationFolder $Mode 2>&1
    if (-not $? -or $LASTEXITCODE -ne 0) {
        throw "WSL installation failed in '$Distribution': $($output -join [Environment]::NewLine)"
    }
}

function GS-InstallSkillDirectory {
    param(
        [Parameter(Mandatory = $true)]
        [string]$SourcePath,

        [Parameter(Mandatory = $true)]
        [string]$DestinationFolder,

        [Parameter(Mandatory = $true)]
        [ValidateSet("Link", "Copy")]
        [string]$Mode
    )

    $ErrorActionPreference = 'Stop'
    $DestinationFolder = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($DestinationFolder)
    $resolvedSourcePath = (Resolve-Path -LiteralPath $SourcePath).ProviderPath

    if ($DestinationFolder -match '^\\\\(?:wsl\.localhost|wsl\$)\\([^\\]+)(?:\\|$)') {
        GS-InstallWslSkillDirectory -Distribution $Matches[1] -SourcePath $resolvedSourcePath -DestinationFolder $DestinationFolder -Mode $Mode
        return
    }

    $destParent = Split-Path -Path $DestinationFolder -Parent
    if (!(Test-Path -LiteralPath $destParent)) {
        New-Item -ItemType Directory -Path $destParent -Force | Out-Null
    }

    if (Test-Path -LiteralPath $DestinationFolder) {
        if (GS-TestDirectoryLink -Path $DestinationFolder) {
            # Remove the junction itself without recursing into the source.
            [System.IO.Directory]::Delete($DestinationFolder)
        }
        elseif ($Mode -eq "Link") {
            throw "Destination already exists and is not a link: $DestinationFolder. Remove it manually or run getskill -c to copy/merge."
        }
    }

    if ($Mode -eq "Copy") {
        Copy-Item -LiteralPath $resolvedSourcePath -Destination $destParent -Recurse -Force
        return
    }

    New-Item -ItemType Junction -Path $DestinationFolder -Target $resolvedSourcePath | Out-Null
}

function getskill {
    param(
        [switch]$c
    )

    $skillsDir = "You clone the address of this project"
    $targetSubFolder = ".\.agents\skills"
    $installMode = if ($c) { "Copy" } else { "Link" }

    if (!(Test-Path -LiteralPath $skillsDir -PathType Container)) {
        Write-Host "[ERROR] Directory $skillsDir not found." -ForegroundColor Red
        return
    }

    $selectionLines = @(GS-GetSkillSelectionLines -RootPath $skillsDir)
    if ($selectionLines.Count -eq 0) {
        Write-Host "[ERROR] No skills found in $skillsDir." -ForegroundColor Red
        return
    }

    $selectedLines = $selectionLines |
        fzf -m --prompt="Select skills or sets to install: " --delimiter "`t" --nth 2 --tiebreak=begin,length,index

    if ($null -eq $selectedLines) {
        return
    }

    foreach ($selectedLine in @($selectedLines)) {
        if ([string]::IsNullOrWhiteSpace($selectedLine)) {
            continue
        }

        $skillRelPath = GS-GetSkillSelectionPath -SelectionLine $selectedLine
        if ([string]::IsNullOrWhiteSpace($skillRelPath)) {
            continue
        }

        try {
            $sourcePath = Join-Path -Path $skillsDir -ChildPath $skillRelPath -ErrorAction Stop
            $targetBasePath = Join-Path -Path $ExecutionContext.SessionState.Path.CurrentLocation -ChildPath $targetSubFolder -ErrorAction Stop
            $destinationFolder = Join-Path -Path $targetBasePath -ChildPath $skillRelPath -ErrorAction Stop
            GS-InstallSkillDirectory -SourcePath $sourcePath -DestinationFolder $destinationFolder -Mode $installMode
            if ($installMode -eq "Copy") {
                Write-Host "[SUCCESS] Copied folder '$skillRelPath' into '$targetSubFolder'" -ForegroundColor Green
            }
            else {
                Write-Host "[SUCCESS] Linked folder '$skillRelPath' into '$targetSubFolder'" -ForegroundColor Green
            }
        }
        catch {
            Write-Host "[ERROR] Failed to install '$skillRelPath': $($_.Exception.Message)" -ForegroundColor Red
        }
    }
}
