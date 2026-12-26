# PowerShell 7. Operates only on the configured ReDroid container.
param([ValidateSet('Start','Status','Stop')][string]$Action='Status',
      [ValidateSet('dy')][string]$Android='dy')
$ErrorActionPreference='Stop'
. "$PSScriptRoot\Config.ps1"
$wslArgs='-d',$nmd.Distro,'-u','root','--exec'
$name=$expected
$data=$nmd.Data
# Bound individual clients. Never kill a process tree or a shared ADB server.
function Invoke-Client($File,[string[]]$Arguments,$Seconds=8,[switch]$Probe){
    $si=[Diagnostics.ProcessStartInfo]::new($File)
    $si.UseShellExecute=$false
    $si.CreateNoWindow=$si.RedirectStandardOutput=$si.RedirectStandardError=$true
    foreach($arg in $Arguments){$si.ArgumentList.Add($arg)}
    $p=[Diagnostics.Process]::Start($si)
    try {
        $out=$p.StandardOutput.ReadToEndAsync()
        $err=$p.StandardError.ReadToEndAsync()
        if(!$p.WaitForExit(1000*$Seconds)){
            $p.Kill()
            if($Probe){return}
            throw "$File client timed out after $Seconds s. Check Status before retrying."
        }
        if(!$out.Wait(1500) -or !$err.Wait(1500)){throw "$File stream timeout"}
        if($p.ExitCode){
            if($Probe){return}
            throw "$File failed ($($p.ExitCode)): $($err.Result.Trim())"
        }
        ($out.Result -replace '\x00','').Trim()
    } finally {$p.Dispose()}
}
function Test-Ubuntu {
    (Invoke-Client wsl.exe @('--list','--running','--quiet')) -cmatch ('(?m)^'+[regex]::Escape($nmd.Distro)+'\r?$')
}
function Get-Target([switch]$WaitDocker){
    # Query only identity and state, never log container environment variables.
    $format='{{.Id}} {{.Name}} {{.Image}} {{len .Mounts}}{{range .Mounts}} {{.Type}} {{.Source}} {{.Destination}} {{.RW}}{{end}} ' +
        '{{range $port,$bindings := .HostConfig.PortBindings}}{{range $bindings}}{{$port}} {{.HostIp}}:{{.HostPort}} {{end}}{{end}}{{.State.Status}} {{.Config.Image}}'
    $timer=[Diagnostics.Stopwatch]::StartNew()
    do {
        try {
            $row=Invoke-Client wsl.exe ($wslArgs+@('docker','container','inspect','-f',$format,$name))
            break
        } catch {
            if(!$WaitDocker -or $timer.Elapsed.TotalSeconds -ge 20){throw}
            Start-Sleep 1
        }
    } while($true)
    $identity=[regex]::Escape("/$name")
    $mount=[regex]::Escape("1 bind $data /data true 5555/tcp $serial")
    $image=if($nmd.ImageId){[regex]::Escape($nmd.ImageId)}else{'sha256:[0-9a-f]{64}'}
    if($row -cnotmatch "^([a-f0-9]{64}) $identity $image $mount (running|created|exited) (\S+)$" -or $Matches[3] -cne $nmd.Image){
        throw 'Unexpected nmdphone identity, mount, port or state. Inspect manually.'
    }
    [pscustomobject]@{Id=$Matches[1];State=$Matches[2];Tag=$Matches[3]}
}
function Confirm-State($Expected){
    if(!(Test-Ubuntu)){throw 'Ubuntu went offline. Container state unknown.'}
    $check=Get-Target
    if($check.Id -cne $id -or $check.State -cne $Expected){throw "Cannot confirm nmdphone $Expected. Check Status."}
}
function Invoke-Device([string[]]$Command,[switch]$Probe){
    Invoke-Client $adb (@('-s',$serial)+$Command) -Probe:$Probe
}

function Test-MaoAndroidReady {
    $state=Invoke-Device 'shell','getprop sys.boot_completed; service check package; service check activity; service check SurfaceFlinger' -Probe
    return ($state -replace '\r','') -ceq "1`nService package: found`nService activity: found`nService SurfaceFlinger: found"
}
# ReDroid-Window imports the bounded ADB client inside a private function scope.
if($MyInvocation.InvocationName -eq '.'){return}
if($Action -ne 'Start' -and !(Test-Ubuntu)){'Ubuntu offline';return}
if($Action -eq 'Status'){
    $target=Get-Target
    "$($target.State) $($target.Tag)"
    if($target.State -eq 'running'){
        if((Invoke-Device 'shell','getprop','ro.boot.maord' -Probe) -ceq $name){
            if(Test-MaoAndroidReady){'1'}else{'Android booting or core services unavailable'}
        } else {'ADB unavailable or wrong device'}
    }
    return
}

$lock=[Threading.Mutex]::new($false,'Local\NmdReDroidLifecycle')
$held=$false
try {
    try {$held=$lock.WaitOne(0)} catch [Threading.AbandonedMutexException] {$held=$true}
    if(!$held){throw 'Another nmdphone lifecycle operation is in progress.'}
    if($Action -eq 'Start'){$null=Invoke-Client wsl.exe ($wslArgs+@('true')) 30}
    $target=Get-Target -WaitDocker:($Action -eq 'Start')
    $id=$target.Id
    if($Action -eq 'Stop'){
        if($target.State -ne 'running'){return}
        if((Invoke-Device 'shell','getprop','ro.boot.maord' -Probe) -ceq $name){
            & "$PSScriptRoot\ReDroid-Close.ps1"
        }
        $null=Invoke-Client wsl.exe ($wslArgs+@('sync','-f',$data)) 30
        Confirm-State running
        try {$null=Invoke-Client wsl.exe ($wslArgs+@('docker','stop','-t','20',$id)) 35}
        catch {Write-Warning $_.Exception.Message}
        Confirm-State exited
        # Address the existing server explicitly. Do not start one just for cleanup.
        try {
            $listener=Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort 5037 -State Listen -ErrorAction SilentlyContinue
            if($listener -and (Get-Process -Id $listener.OwningProcess -ErrorAction SilentlyContinue).Path -eq $adb){
                $null=Invoke-Client $adb @('-H','127.0.0.1','-P','5037','disconnect',$serial) 5
            }
        } catch {Write-Warning "nmdphone stopped, ADB cleanup failed: $_"}
        return
    }
    if(!(Test-Path "$PSScriptRoot\build\classes.dex")){throw 'Run MaoNodes-Build.ps1 first'}
    if($target.State -ne 'running'){
        try {$null=Invoke-Client wsl.exe ($wslArgs+@('docker','start',$id)) 35}
        catch {Write-Warning $_.Exception.Message}
        Confirm-State running
    }
    # Keep one WSL client alive until this container exits.
    $watch=Get-CimInstance Win32_Process -Filter "Name='wsl.exe'" -OperationTimeoutSec 5 |
        Where-Object CommandLine -Match "docker wait $id\s*$"
    if(!$watch){Start-Process wsl.exe -ArgumentList "-d $($nmd.Distro) -u root -- docker wait $id" -WindowStyle Hidden}
    $timer=[Diagnostics.Stopwatch]::StartNew()
    $adbdKicked=$false
    do {
        $marker=Invoke-Device 'shell','getprop','ro.boot.maord' -Probe
        if($marker -and $marker -cne $name){throw 'Unexpected device'}
        if(!$marker){
            if(!$adbdKicked -and $timer.Elapsed.TotalSeconds -ge 6){
                $null=Invoke-Client wsl.exe ($wslArgs+@('docker','exec',$name,'start','adbd')) 8 -Probe
                $adbdKicked=$true
            }
            $null=Invoke-Client $adb @('connect',$serial) -Probe
        }
        elseif(Test-MaoAndroidReady){break}
        if($timer.Elapsed.TotalSeconds -ge 120){throw 'Boot incomplete. Check Status and retry Start.'}
        Start-Sleep 2
    } while($true)
    if((Invoke-Device 'shell','getprop','ro.boot.maord') -cne $name){throw 'Unexpected device'}
    $path='/data/local/tmp/MaoNodes.dex'
    $hash=(Get-FileHash "$PSScriptRoot\build\classes.dex").Hash
    if(((Invoke-Device 'shell','sha256sum',$path -Probe) -split '\s+')[0] -ne $hash){
        $null=Invoke-Device 'push',"$PSScriptRoot\build\classes.dex","$path.new"
        $null=Invoke-Device 'shell',"chmod 400 $path.new && mv $path.new $path"
        if(((Invoke-Device 'shell','sha256sum',$path) -split '\s+')[0] -ne $hash){throw 'Control deployment failed'}
    }
    "$name ready on $serial"
} finally {
    if($held){$lock.ReleaseMutex()}
    $lock.Dispose()
}
