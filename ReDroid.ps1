#requires -Version 7.0
# One existing container only. Only Start may wake the configured distribution.
param([ValidateSet('Preflight','Start','Status','Stop')][string]$Action='Status',
      [ValidateSet('dy')][string]$Android='dy',
      [switch]$Deploy)
$ErrorActionPreference='Stop'
. "$PSScriptRoot\Config.ps1"
$wslArgs='-d',$nmd.Distro,'-u','root','--exec'
$name=$expected
$data=$nmd.Data
$dexFile=Join-Path $nmd.BuildDir 'classes.dex'
$remoteDex='/data/local/tmp/MaoNodes.dex'
$wifiScript=Join-Path $PSScriptRoot 'ReDroidWifi\staging\bringup_native_wifi.sh'
$touchScript=Join-Path $PSScriptRoot 'ReDroidSurface\input\touch_lifecycle.sh'
$coreQuery='getprop sys.boot_completed; service check package; service check activity; service check SurfaceFlinger'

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
            throw [TimeoutException]::new("$File client timed out after $Seconds s. Check Status before retrying.")
        }
        if(!$out.Wait(1500) -or !$err.Wait(1500)){throw [TimeoutException]::new("$File stream timeout")}
        if($p.ExitCode){
            if($Probe){return}
            $failure=[InvalidOperationException]::new("$File failed ($($p.ExitCode)): $($err.Result.Trim())")
            $failure.Data['ExitCode']=$p.ExitCode
            throw $failure
        }
        ($out.Result -replace '\x00','').Trim()
    } finally {$p.Dispose()}
}
function Test-NmdDistro {
    (Invoke-Client wsl.exe @('--list','--running','--quiet')) -cmatch ('(?m)^'+[regex]::Escape($nmd.Distro)+'\r?$')
}

function Get-Target([switch]$WaitDocker){
    # Do not print Docker environment variables or the full boot command.
    $format='{{.Id}} {{.Name}} {{.Image}} {{len .Mounts}}{{range .Mounts}} {{.Type}} {{.Source}} {{.Destination}} {{.RW}}{{end}} ' +
        '{{len .HostConfig.PortBindings}} {{range $port,$bindings := .HostConfig.PortBindings}}{{range $bindings}}{{$port}} {{.HostIp}}:{{.HostPort}} {{end}}{{end}}' +
        '{{.State.Status}} {{.Config.Image}} {{json .Config.Cmd}}'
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
    $mount=[regex]::Escape("1 bind $data /data true 1 5555/tcp $serial")
    $image=if($nmd.ImageId){[regex]::Escape($nmd.ImageId)}else{'sha256:[0-9a-f]{64}'}
    if($row -cnotmatch "^([a-f0-9]{64}) $identity ($image) $mount (running|created|exited) (\S+) (\[.*\])\z" -or
       $Matches[4] -cne $nmd.Image){
        throw 'Unexpected container identity, image, mount, port or state. Inspect manually.'
    }
    $target=[pscustomobject]@{Id=$Matches[1];ImageId=$Matches[2];State=$Matches[3];Tag=$Matches[4]}
    try {$bootArgs=ConvertFrom-Json -InputObject $Matches[5] -ErrorAction Stop}
    catch {throw 'Cannot verify Android boot arguments'}
    $markers=@($bootArgs | Where-Object {$_ -clike 'androidboot.maord=*'})
    if($markers.Count -ne 1 -or $markers[0] -cne "androidboot.maord=$name"){
        throw 'Unexpected or missing Android boot marker in container configuration'
    }
    $target
}

function Confirm-State($ContainerId,$State){
    if(!(Test-NmdDistro)){throw 'Distribution went offline. Container state unknown.'}
    $check=Get-Target
    if($check.Id -cne $ContainerId -or $check.State -cne $State){throw "Cannot confirm $name $State. Check Status."}
}
function Invoke-Device([string[]]$Command,[switch]$Probe){
    Invoke-Client $adb (@('-s',$serial)+$Command) -Probe:$Probe
}
function Assert-NmdDevice {
    if((Invoke-Device 'shell','getprop','ro.boot.maord') -cne $name){throw 'Unexpected or unavailable Android device'}
}
function Test-NmdCore([string]$Response){
    ($Response -replace '\r','') -ceq "1`nService package: found`nService activity: found`nService SurfaceFlinger: found"
}
function Invoke-NativeWifi([ValidateSet('--apply','--rollback','--status')][string]$Mode){
    if(!$nmd.NativeWifi){return}
    $linuxPath=Invoke-Client wsl.exe ($wslArgs+@('wslpath','-a','-u',$wifiScript))
    if(!$linuxPath.StartsWith('/')){throw 'Cannot resolve native Wi-Fi script inside WSL'}
    $arguments=$wslArgs+@('bash',$linuxPath,$Mode,'--container',$name,'--adb-port',"$($nmd.Port)")
    if($nmd.WifiSsid){$arguments+=@('--ssid',$nmd.WifiSsid)}
    if($Mode -eq '--status'){
        try {
            $null=Invoke-Client wsl.exe $arguments 20
            'Native Wi-Fi link: healthy'
        } catch [TimeoutException] {
            'Native Wi-Fi link: health check timed out'
        } catch {
            switch($_.Exception.Data['ExitCode']){
                1 {'Native Wi-Fi link: unhealthy'}
                2 {'Native Wi-Fi link: inactive (no session)'}
                4 {'Native Wi-Fi link: prerequisites or session ownership invalid'}
                default {'Native Wi-Fi link: health check failed'}
            }
        }
        return
    }
    $timeout=if($Mode -eq '--apply'){180}else{45}
    $null=Invoke-Client wsl.exe $arguments $timeout
}
function Invoke-VirtualTouch([ValidateSet('--apply','--rollback','--status')][string]$Mode){
    if(!(Test-Path -LiteralPath $touchScript -PathType Leaf)){return}
    $linuxPath=Invoke-Client wsl.exe ($wslArgs+@('wslpath','-a','-u',$touchScript))
    if(!$linuxPath.StartsWith('/')){throw 'Cannot resolve virtual touch script inside WSL'}
    $arguments=$wslArgs+@('bash',$linuxPath,$Mode,'--container',$name)
    if($Mode -eq '--status'){
        try {
            $null=Invoke-Client wsl.exe $arguments 15
            'Virtual touch: healthy (fts_ts)'
        } catch [TimeoutException] {
            'Virtual touch: health check timed out'
        } catch {
            switch($_.Exception.Data['ExitCode']){
                1 {'Virtual touch: unhealthy'}
                2 {'Virtual touch: inactive'}
                default {'Virtual touch: health check failed'}
            }
        }
        return
    }
    $timeout=if($Mode -eq '--apply'){45}else{20}
    $null=Invoke-Client wsl.exe $arguments $timeout
}

function Show-NmdDefaultNetwork($ContainerId,[switch]$Wait){
    # Filter inside Android. Never return network IDs, addresses, SSIDs or the raw dump.
    # Only the active agent's own ID counts, not a nested reference or another network.
    $query=@'
/system/bin/dumpsys connectivity | /system/bin/awk '
/^[ \t]*Active default network:[ \t]+/ {
  if ($NF == "none") { print "none"; exit }
  if ($NF ~ /^[0-9]+$/) id=$NF
  next
}
/^[ \t]*Network Requests:/ { exit }
id && index($1,"NetworkAgentInfo{network{" id "}") == 1 {
  if (!match($0,/InterfaceName: [^[:space:]}]+/)) exit
  dev=substr($0,RSTART+15,RLENGTH-15)
  if (dev != "wlan0" && dev != "eth0") dev="other"
  if (match($0,/Transports: [A-Z0-9_|]+/)) transport=substr($0,RSTART+12,RLENGTH-12)
  state="unconfirmed"
  if (match($0,/Capabilities: [A-Z0-9_&]+/)) {
    caps=substr($0,RSTART,RLENGTH)
    state=(caps ~ /[ &]VALIDATED(&|$)/ ? "validated" : "unvalidated")
  }
  if (dev == "wlan0" && transport != "WIFI" && transport != "TRANSPORT_WIFI") state="unconfirmed"
  print dev, state
  exit
}'
'@
    $arguments=$wslArgs+@('docker','exec',$ContainerId,'/system/bin/sh','-c',$query)
    $timer=[Diagnostics.Stopwatch]::StartNew()
    do {
        $seconds=[Math]::Min(3,[int][Math]::Floor(10-$timer.Elapsed.TotalSeconds))
        if($seconds -lt 1){break}
        try {$result=Invoke-Client wsl.exe $arguments $seconds -Probe}
        catch {$result=$null}
        if($result -ceq 'wlan0 validated'){
            'Android default network: wlan0 validated'
            return
        }
        if(!$Wait -or $timer.ElapsedMilliseconds -ge 8000){break}
        Start-Sleep -Milliseconds 1000
    } while($true)
    if($result -cnotmatch '^(none|(wlan0|eth0|other) (validated|unvalidated|unconfirmed))\z'){$result='unknown'}
    "Android default network: $result"
    Write-Warning 'Android has no confirmed validated wlan0 default. Local diagnostics remain available.'
}

function Get-NmdLocalHash {
    if(!(Test-Path -LiteralPath $dexFile -PathType Leaf)){throw 'Missing classes.dex. Run MaoNodes-Build.ps1 first.'}
    (Get-FileHash -Algorithm SHA256 -LiteralPath $dexFile).Hash.ToLowerInvariant()
}
function Read-NmdDigest([string]$Line,[string]$File){
    if($Line -ceq 'missing'){return 'missing'}
    if($Line -cnotmatch ('^([a-f0-9]{64})\s+'+[regex]::Escape($File)+'\z')){
        throw 'Unable to verify control DEX hash'
    }
    $Matches[1]
}
function Get-NmdMountedHash {
    # Check the bind mount without starting Android, ADB, or a helper container.
    $file="$data/local/tmp/MaoNodes.dex"
    $check='test -d "$1" && ! test -L "$1/local" && ! test -L "$1/local/tmp" && ! test -L "$2" || exit 1; ' +
           'if test -f "$2"; then sha256sum "$2"; elif ! test -e "$2"; then echo missing; else exit 1; fi'
    $line=Invoke-Client wsl.exe ($wslArgs+@('sh','-c',$check,'check-dex',$data,$file))
    Read-NmdDigest $line $file
}
function Get-NmdDeviceHash([string]$File){
    $check="test ! -L $File || exit 1; if test -f $File; then sha256sum $File; elif test ! -e $File; then echo missing; else exit 1; fi"
    Read-NmdDigest (Invoke-Device 'shell',$check) $File
}
function Assert-NmdDexPolicy($LocalHash,$MountedHash,[bool]$AllowDeploy){
    if($MountedHash -cne $LocalHash -and !$AllowDeploy){
        $reason=if($MountedHash -ceq 'missing'){'missing'}else{'different'}
        throw "Control DEX is $reason. Review Preflight, then use ReDroid.ps1 Start -Deploy or MaoNodes-Build.ps1 -Deploy to install explicitly."
    }
}

function Sync-NmdControl($ContainerId,$LocalHash,$MountedHash,[bool]$AllowDeploy){
    Confirm-State $ContainerId running
    Assert-NmdDevice
    if((Get-NmdDeviceHash $remoteDex) -cne $MountedHash){throw 'Device DEX differs from checked data mount. Retry Preflight.'}
    Assert-NmdDexPolicy $LocalHash $MountedHash $AllowDeploy
    if($MountedHash -ceq $LocalHash){return}

    $stage="$remoteDex.new.$([guid]::NewGuid().ToString('N'))"
    try {
        $null=Invoke-Device 'push',$dexFile,$stage
        if((Get-NmdDeviceHash $stage) -cne $LocalHash){throw 'Staged control DEX hash mismatch'}
        Confirm-State $ContainerId running
        Assert-NmdDevice
        if((Get-NmdDeviceHash $remoteDex) -cne $MountedHash){throw 'Control DEX changed during deployment'}
        $null=Invoke-Device 'shell',"chmod 400 $stage && mv $stage $remoteDex"
        $stage=$null
        if((Get-NmdDeviceHash $remoteDex) -cne $LocalHash -or (Get-NmdMountedHash) -cne $LocalHash){
            throw 'Control deployment verification failed'
        }
    } finally {
        if($stage -and (Invoke-Device 'shell','getprop','ro.boot.maord' -Probe) -ceq $name){
            $null=Invoke-Device 'shell',"rm -f $stage" -Probe
        }
    }
}

function Start-NmdWatcher($ContainerId){
    # Keep the distribution alive only for this container's lifetime.
    $watch=Get-CimInstance Win32_Process -Filter "Name='wsl.exe'" -OperationTimeoutSec 5 |
        Where-Object CommandLine -Match "docker wait $ContainerId\s*$"
    if(!$watch){
        Start-Process wsl.exe -ArgumentList "-d $($nmd.Distro) -u root --exec docker wait $ContainerId" -WindowStyle Hidden
    }
}
function Wait-NmdDevice($ContainerId,[switch]$Boot){
    $timer=[Diagnostics.Stopwatch]::StartNew()
    $timeout=if($Boot){120}else{15}
    $lastAdbdKick=-10.0
    do {
        $marker=Invoke-Device 'shell','getprop','ro.boot.maord' -Probe
        if($marker -and $marker -cne $name){throw 'Unexpected Android device'}
        if(!$marker){
            $elapsed=$timer.Elapsed.TotalSeconds
            if($Boot -and $elapsed -ge 6 -and ($elapsed - $lastAdbdKick) -ge 8){
                Confirm-State $ContainerId running
                $null=Invoke-Client wsl.exe ($wslArgs+@('docker','exec',$ContainerId,'start','adbd')) 8 -Probe
                $lastAdbdKick=$elapsed
            }
            $null=Invoke-Client $adb @('connect',$serial) -Probe
        } elseif(Test-NmdCore (Invoke-Device 'shell',$coreQuery -Probe)){return}
        if($timer.Elapsed.TotalSeconds -ge $timeout){throw 'Android core services or ADB unavailable. Check Status.'}
        Start-Sleep 2
    } while($true)
}
function Disconnect-NmdDevice {
    # Do not start an ADB server for cleanup, or touch another server or serial.
    try {
        $listener=Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort 5037 -State Listen -ErrorAction SilentlyContinue
        if($listener -and (Get-Process -Id $listener.OwningProcess -ErrorAction SilentlyContinue).Path -eq $adb){
            $null=Invoke-Client $adb @('-H','127.0.0.1','-P','5037','disconnect',$serial) 5
        }
    } catch {Write-Warning "Container stopped, ADB cleanup failed: $_"}
}

function Show-NmdStatus($Target,[switch]$Preflight){
    "$($Target.State) $($Target.Tag)"
    if($Preflight){
        "Container: $name $($Target.Id)"
        "Image: $($Target.ImageId)"
        "Mount: $data -> /data (rw)"
        "Port: $serial -> 5555/tcp"
        "Control: $dexFile"
        $local=Get-NmdLocalHash
        $mounted=Get-NmdMountedHash
        "Local SHA256: $local"
        "Mounted SHA256: $mounted"
        if($local -cne $mounted){'Control: explicit deployment required'}else{'Control: matching'}
    }
    if($Target.State -eq 'running'){
        # Query via Docker so a read-only check never launches an ADB server.
        $exec=$wslArgs+@('docker','exec',$Target.Id)
        $marker=Invoke-Client wsl.exe ($exec+@('getprop','ro.boot.maord')) -Probe
        if($marker -cne $name){
            if($Preflight){throw 'Unexpected or unavailable running Android boot marker'}
            'Android boot marker unavailable or wrong device'
            return
        }
        if(Test-NmdCore (Invoke-Client wsl.exe ($exec+@('sh','-c',$coreQuery)) -Probe)){'1'}
        else {'Android booting or core services unavailable'}
        Invoke-VirtualTouch '--status'
    }
    if($nmd.NativeWifi){
        Invoke-NativeWifi '--status'
        if($Target.State -eq 'running'){Show-NmdDefaultNetwork $Target.Id}
    } else {'Network: native Wi-Fi disabled'}
}

function Stop-NmdTarget($Target){
    if($Target.State -eq 'running'){
        $adb=Resolve-NmdTool $adb 'adb.exe'
        Wait-NmdDevice $Target.Id
        Confirm-State $Target.Id running
        Assert-NmdDevice
        & "$PSScriptRoot\ReDroid-Close.ps1"
        $null=Invoke-Client wsl.exe ($wslArgs+@('sync','-f',$data)) 30
        Confirm-State $Target.Id running
        try {$null=Invoke-Client wsl.exe ($wslArgs+@('docker','stop','-t','20',$Target.Id)) 35}
        catch {Write-Warning $_.Exception.Message}
        Confirm-State $Target.Id exited
    }
    # A previous Stop may have exited before it released its host session.
    try {Invoke-VirtualTouch '--rollback'}
    catch {Write-Warning "Virtual touch cleanup failed: $_"}
    try {Invoke-NativeWifi '--rollback'}
    finally {if($Target.State -eq 'running'){Disconnect-NmdDevice}}
}

function Invoke-NmdLifecycle([ValidateSet('Start','Status','Preflight','Stop','Deploy')]$Mode,[switch]$AllowDeploy){
    if($Mode -ne 'Start' -and !(Test-NmdDistro)){
        if($Mode -in 'Preflight','Deploy'){throw "Distribution $($nmd.Distro) offline. Start it separately first."}
        "$($nmd.Distro) offline"
        return
    }
    if($nmd.NativeWifi -and $Mode -ne 'Deploy' -and !(Test-Path -LiteralPath $wifiScript -PathType Leaf)){
        throw 'NativeWifi enabled but ReDroidWifi/staging/bringup_native_wifi.sh is missing'
    }
    if($Mode -in 'Start','Deploy'){
        $local=Get-NmdLocalHash
        $adb=Resolve-NmdTool $adb 'adb.exe'
    }
    if($Mode -eq 'Start'){$null=Invoke-Client wsl.exe ($wslArgs+@('true')) 30}
    $target=Get-Target -WaitDocker:($Mode -eq 'Start')
    if($Mode -in 'Status','Preflight'){Show-NmdStatus $target -Preflight:($Mode -eq 'Preflight'); return}
    if($Mode -eq 'Stop'){Stop-NmdTarget $target; return}

    $mounted=Get-NmdMountedHash
    Assert-NmdDexPolicy $local $mounted $AllowDeploy
    if($Mode -eq 'Deploy'){
        if($target.State -ne 'running'){throw 'Deployment requires a running container'}
        Wait-NmdDevice $target.Id
        Sync-NmdControl $target.Id $local $mounted $AllowDeploy
        return
    }
    if($target.State -ne 'running'){
        try {$null=Invoke-Client wsl.exe ($wslArgs+@('docker','start',$target.Id)) 35}
        catch {Write-Warning $_.Exception.Message}
        Confirm-State $target.Id running
    }
    Start-NmdWatcher $target.Id
    Wait-NmdDevice $target.Id -Boot
    Sync-NmdControl $target.Id $local $mounted $AllowDeploy
    'Android: core services ready, control DEX verified'
    if(Test-Path -LiteralPath $touchScript -PathType Leaf){
        Confirm-State $target.Id running
        Invoke-VirtualTouch '--apply'
        'Virtual touch: ready (fts_ts)'
    }
    if($nmd.NativeWifi){
        Confirm-State $target.Id running
        Invoke-NativeWifi '--apply'
        Wait-NmdDevice $target.Id
        'Native Wi-Fi link: ready'
        Show-NmdDefaultNetwork $target.Id -Wait
    } else {'Network: native Wi-Fi disabled'}
    "$name control ready on $serial"
}

# Window imports the bounded ADB client. Build imports the same deployment
# checks and command lock without running a second lifecycle command.
if($MyInvocation.InvocationName -eq '.'){return}
if($Deploy -and $Action -ne 'Start'){throw '-Deploy is valid only with Start'}
Invoke-NmdLocked {Invoke-NmdLifecycle $Action -AllowDeploy:$Deploy}
