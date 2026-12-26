# PowerShell 7. One interactive or read-only scrcpy session for nmdphone.
param([ValidateSet('dy')][string]$Android='dy',
      [switch]$CheckDisplay,[switch]$ViewOnly)
$ErrorActionPreference='Stop'
. "$PSScriptRoot\Config.ps1"
$title='nmdphone'
$exe=Resolve-NmdTool $nmd.Scrcpy 'scrcpy.exe'
$adb=Resolve-NmdTool $adb 'adb.exe'

function Read-Android($Query){
    . "$PSScriptRoot\ReDroid.ps1"
    if((Invoke-Device 'shell','getprop','ro.boot.maord') -cne $expected){throw 'Device offline or wrong instance'}
    (Invoke-Device 'shell',$Query) -split '\r?\n'
}
function Get-MirrorHealth {
    $rows=Read-Android @'
getprop sys.boot_completed
service check input
service check window
ps -A -w -o PID,ETIME,ARGS | grep -E '^[ ]*[0-9]+[ ]+[^ ]+[ ]+(system_server$|(/system/bin/)?app_process[^ ]* .*com\.genymobile\.scrcpy\.Ser)'
dumpsys display | grep -E 'Display Devices:|DisplayDeviceInfo'
pidof system_server
'@
    $server=@($rows -match '^\s*\d+\s+\S+\s+system_server$')
    if($rows[0] -ne '1' -or 'Service input: found' -notin $rows -or 'Service window: found' -notin $rows -or
       !($rows -match 'DisplayDeviceInfo\{.*uniqueId="local:0"') -or $server.Count -ne 1 -or
       $server[0] -notmatch '^\s*(\d+)\s+(\S+)\s+system_server$' -or $Matches[1] -ne $rows[-1]){
        throw 'Android services not ready or restarting. Retry after boot.'
    }
    $age=$Matches[2]
    $mirrors=@($rows -match 'DisplayDeviceInfo\{"scrcpy".*virtual:com\.android\.shell,')
    [pscustomobject]@{
        SystemServer=$rows[-1];Age=$age;Mirrors=$mirrors
        OnlyLocal=[bool]($rows -match '^Display Devices: size=1$')
        Servers=@($rows -match '^\s*\d+\s+\S+\s+(?:/system/bin/)?app_process\S* .*com\.genymobile\.scrcpy\.Ser')
    }
}
if($CheckDisplay){
    $health=Get-MirrorHealth
    # Match the foreground window by window ID. Other apps may have hidden secure windows.
    $all=Read-Android 'dumpsys window'
    $rows=@($all | Where-Object {$_ -match 'mCurrentFocus=Window|^  Window #\d+ Window|^      fl=|mDisableSecureWindows='})
    $disabled=[bool]($rows | Where-Object {$_ -match 'mDisableSecureWindows=true'})
    $focus=@($rows | Where-Object {$_ -match 'mCurrentFocus=Window\{'})
    if($focus.Count -ne 1 -or $focus[0] -notmatch 'mCurrentFocus=Window\{([0-9a-f]+) u\d+ ([^ }]+)'){throw 'Focus changing or ambiguous. Retry after page settles.'}
    $windowId=$Matches[1]
    $component=$Matches[2]
    $flags=$null
    $current=$false
    foreach($line in $rows){
        if($line -match '^  Window #\d+ Window\{([0-9a-f]+) '){$current=$Matches[1] -eq $windowId}
        elseif($current -and $line -match '^      fl=(.*)$'){$flags=$Matches[1];break}
    }
    if($null -eq $flags){throw 'Could not identify foreground window flags'}
    $mirror=$health.Mirrors
    $protected=($flags -match '\bSECURE\b') -and !$disabled
    $state=if(!$mirror.Count){'NoMirror'}elseif($mirror.Count -gt 1){'MultipleMirrors'}elseif($protected -and $mirror[0] -notmatch '\bFLAG_SECURE\b'){'ProtectedWindow'}else{'CheckRendering'}
    [pscustomobject]@{Device=$expected;Foreground=$component;SecureWindow=$protected;SecureDisabled=$disabled;MirrorStatus=$state;SystemServer=$health.SystemServer}
    return
}


function Get-ProjectClient {
    # Include clients still starting, even if Windows has not assigned a title yet.
    $clients=@(Get-CimInstance Win32_Process -Filter "Name='scrcpy.exe'" -OperationTimeoutSec 5 |
        Where-Object { $_.ExecutablePath -eq $exe -and $_.CommandLine -match ('(?:^|\s)-s\s+'+[regex]::Escape($serial)+'(?:\s|$)') })
    if(!$clients.Count){return}
    if($clients.Count -ne 1 -or $clients[0].CommandLine -notmatch '\s--window-title\s+nmdphone(?:\s|$)'){
        throw 'Another scrcpy client targets nmdphone. Check the existing session.'
    }
    $p=Get-Process -Id $clients[0].ProcessId
    if($p.Path -ne $exe -or $p.MainWindowTitle -cne $title -or !$p.Responding){
        throw "scrcpy PID $($p.Id) is starting or unresponsive. Inspect it before retrying."
    }
    if([bool]$ViewOnly -ne ($clients[0].CommandLine -match '\s--no-control(?:\s|$)')){
        throw 'Existing window uses a different control mode. Close it before switching modes.'
    }
    $p
}
function Get-AgeSeconds($Age){
    if($Age -notmatch '^(?:([0-9]{2}):)?(\d\d):(\d\d)$'){return -1}
    3600*[int]$Matches[1]+60*[int]$Matches[2]+[int]$Matches[3]
}
function Get-DetachedPeer($Process,$Health){
    # Only recover an old window after a confirmed framework restart. ETIME
    # beyond one day or a missing timestamp is deliberately treated as ambiguous.
    $seconds=Get-AgeSeconds $Health.Age
    $age=([datetime]::Now-$Process.StartTime).TotalSeconds
    if(!$Health.OnlyLocal -or $Health.Mirrors.Count -or $seconds -lt 10 -or $age -le ($seconds+5)){return}
    if(!$Health.Servers.Count){return 'gone'}
    # An orphan app_process may outlive system_server. Match its version,
    # launch time and stream configuration. Never signal the Android process.
    if($Health.Servers.Count -ne 1 -or $Health.Servers[0] -cnotmatch '^\s*(\d+)\s+(\S+)\s+(?:/system/bin/)?app_process\S* / com\.genymobile\.scrcpy\.Server 5\.1 (.+)$'){return}
    $peer=$Matches[1]
    $flags=$Matches[3]
    $serverAge=Get-AgeSeconds $Matches[2]
    if($serverAge -le ($seconds+5) -or [Math]::Abs($age-$serverAge) -gt 10){return}
    if($flags -notmatch '\baudio=false\b' -or $flags -notmatch '\bvideo_bit_rate=5000000\b' -or
       $flags -notmatch '\bmax_fps=60(?:\.0+)?\b' -or [bool]$ViewOnly -ne ($flags -match '\bcontrol=false\b')){return}
    $peer
}
function Start-Mirror {
    $si=[Diagnostics.ProcessStartInfo]::new($exe)
    $si.Environment['ADB']=$adb
    $si.UseShellExecute=$false
    $si.CreateNoWindow=$true
    foreach($arg in '-s',$serial,'--window-title',$title,'--window-height','810','--no-audio',
        '--no-clipboard-autosync','--video-codec=h264','--video-bit-rate=5M','--max-fps=60'){
        $si.ArgumentList.Add($arg)
    }
    if($ViewOnly){$si.ArgumentList.Add('--no-control')}else{$si.ArgumentList.Add('--no-mouse-hover')}
    [Diagnostics.Process]::Start($si)
}

if(!(Test-Path -LiteralPath $exe)){throw 'Missing scrcpy'}
$gate=[Threading.Mutex]::new($false,'Local\NmdReDroidWindow')
$held=$false
try {
    try {$held=$gate.WaitOne(0)} catch [Threading.AbandonedMutexException] {$held=$true}
    if(!$held){throw 'Another window launch is in progress.'}
    $existing=Get-ProjectClient
    if($existing){
        $health=Get-MirrorHealth
        if($health.Mirrors.Count -eq 1){
            $existing | Select-Object Id,MainWindowTitle
            return
        }
        $failure="Cannot confirm the mirror for PID $($existing.Id). Inspect the existing window."
        $peer=Get-DetachedPeer $existing $health
        if(!$peer){throw $failure}
        Start-Sleep 2
        $confirm=Get-MirrorHealth
        $same=Get-ProjectClient
        if($confirm.SystemServer -ne $health.SystemServer -or $same.Id -ne $existing.Id -or
           $same.StartTime -ne $existing.StartTime -or $peer -ne (Get-DetachedPeer $existing $confirm)){throw $failure}
        Write-Warning "Android restarted. Reconnecting detached scrcpy PID $($existing.Id)."
        if(!$existing.CloseMainWindow() -or !$existing.WaitForExit(4000)){throw $failure}
    }
    $null=& "$PSScriptRoot\ReDroid.ps1" Start -Android $Android
    $health=Get-MirrorHealth
    if($health.Mirrors.Count -or (Get-ProjectClient)){throw 'Another mirror is active. Check it before retrying.'}
    Write-Warning '原版 scrcpy 允许桌面截屏和录屏。处理隐私页面前请暂停屏幕共享或关闭投屏。'
    if(!$ViewOnly){Write-Warning '手动投屏期间请勿并用 ADB 触摸手势。后台操作时可用 -ViewOnly 只看画面。'}
    $proc=Start-Mirror
    for($i=0;$i -lt 60;$i++){
        if($proc.WaitForExit(200)){throw "scrcpy exited ($($proc.ExitCode))"}
        $proc.Refresh()
        if($proc.MainWindowTitle -ceq $title -and $proc.Responding){
            $after=Get-MirrorHealth
            if($after.SystemServer -ne $health.SystemServer -or $after.Mirrors.Count -ne 1){
                throw "Android restarted or mirror not confirmed. Check scrcpy PID $($proc.Id)."
            }
            $proc | Select-Object Id,MainWindowTitle
            return
        }
    }
    throw "No window reported within 12 s. Inspect scrcpy PID $($proc.Id)."
} finally {
    if($held){$gate.ReleaseMutex()}
    $gate.Dispose()
}
