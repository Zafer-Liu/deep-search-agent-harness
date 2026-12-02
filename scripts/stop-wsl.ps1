$ErrorActionPreference = 'Stop'

$wsl = Join-Path $env:SystemRoot 'System32\wsl.exe'
$stackScript = Join-Path $PSScriptRoot 'stop-stack.sh'

function Wait-WslClient {
    param([System.Diagnostics.Process] $Process, [int] $TimeoutMs, [string] $Step)

    if (-not $Process.WaitForExit($TimeoutMs)) {
        try {
            $Process.Kill()
        } catch [System.InvalidOperationException] {
            if (-not $Process.HasExited) { throw }
        }
        throw "$Step timed out. The WSL client was closed; the distribution was not terminated."
    }
}

try {
    Write-Host '[stop] Checking whether the drtulu2 distribution is running...'
    $info = [System.Diagnostics.ProcessStartInfo]::new()
    $info.FileName = $wsl
    $info.Arguments = '--list --running --quiet'
    $info.UseShellExecute = $false
    $info.RedirectStandardOutput = $true
    $info.StandardOutputEncoding = [System.Text.Encoding]::UTF8
    $list = [System.Diagnostics.Process]::Start($info)
    try {
        $read = $list.StandardOutput.ReadToEndAsync()
        Wait-WslClient -Process $list -TimeoutMs 8000 -Step 'WSL status check'
        if ($list.ExitCode -ne 0) { throw "WSL status check failed (exit code $($list.ExitCode))." }
        if (-not $read.Wait(1000)) { throw 'WSL did not finish returning the distribution list.' }
        # WSL can emit UTF-16LE on a redirected stream. For the ASCII distro name, strip padding/BOM.
        $padding = '[' + [char]0 + [char]0xFEFF + [char]0xFFFD + ']'
        $running = ($read.Result -replace $padding, '') -split '\r?\n' |
            ForEach-Object { $_.Trim() }
    } finally {
        $list.Dispose()
    }

    if ($running -notcontains 'drtulu2') {
        Write-Host '[stop] drtulu2 is not running; nothing to stop.'
        exit 0
    }

    Write-Host '[stop] Opening the local WSL shutdown script (up to 65 seconds)...'
    # Feed the script from Windows, so shutdown does not need the Windows drive mounted in WSL.
    $stop = Start-Process -FilePath $wsl -ArgumentList '-d drtulu2 --cd / --exec /bin/bash --noprofile --norc -s' `
        -RedirectStandardInput $stackScript -NoNewWindow -PassThru
    try {
        Wait-WslClient -Process $stop -TimeoutMs 65000 -Step 'WSL shutdown script'
        $exitCode = $stop.ExitCode
    } finally {
        $stop.Dispose()
    }
    exit $exitCode
} catch {
    [Console]::Error.WriteLine('[stop] ' + $_.Exception.Message)
    exit 1
}
