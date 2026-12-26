# Stop only the six managed apps on nmdphone. A launcher can exempt its next target.
param([ValidateSet('xhs','douyin','heybox','pdd','jd','taobao')][string]$Keep,
      [scriptblock]$Exclusive)
$ErrorActionPreference='Stop'
. "$PSScriptRoot\Config.ps1"
# Shared by Open, MaoNodes and standalone cleanup. Synchronous nested calls
# re-enter on the same thread. Never queue a stale action behind another task.
$gate=[Threading.Mutex]::new($false,'Local\nmdphone.ReDroid')
$owned=$false
try {
    try {$owned=$gate.WaitOne(0)}
    catch [Threading.AbandonedMutexException] {$owned=$true}
    if(!$owned){throw 'nmdphone busy: another operation holds the device lock. Nothing executed.'}
    if($Exclusive){& $Exclusive;return}

$apps=@{
    xhs='com.xingin.xhs'; douyin='com.ss.android.ugc.aweme'; heybox='com.max.xiaoheihe'
    pdd='com.xunmeng.pinduoduo'; jd='com.jingdong.app.mall'; taobao='com.taobao.taobao'
}
if((& $adb -s $serial shell getprop ro.boot.maord) -cne $expected){throw 'Wrong device or offline'}
$targets=@($apps.Keys | Where-Object {$_ -ne $Keep} | ForEach-Object {$apps[$_]})
$packages=& $adb -s $serial shell 'pm list packages -3 -U --user 0'
if($LASTEXITCODE){throw 'Cannot inspect installed packages'}
$installed=@()
$uids=@(foreach($line in $packages){
    if($line -match '^package:(\S+) uid:(\d+)\s*$' -and $Matches[1] -in $targets){$installed+=$Matches[1];$Matches[2]}
})
if(@($packages | Where-Object {$_ -and $_ -notmatch '^package:\S+ uid:\d+\s*$'}).Count){throw 'Unexpected package format'}
function Get-NmdCoreProcesses {
    $ids=& $adb -s $serial shell 'pidof surfaceflinger && pidof system_server'
    if($LASTEXITCODE -or @($ids).Count -ne 2 -or ($ids -join ':') -notmatch '^\d+:\d+$'){
        throw 'Android core processes unavailable. Check ReDroid.ps1 Status before switching apps.'
    }
    $ids -join ':'
}
$coreBefore=Get-NmdCoreProcesses
if($installed.Count){
$commands=$installed | ForEach-Object {"am force-stop --user 0 $_"}
& $adb -s $serial shell ($commands -join ' && ')
if($LASTEXITCODE){throw 'App stop failed'}
}
$clean=0
foreach($delay in 250,500,750,1000){
    Start-Sleep -Milliseconds $delay
    $rows=& $adb -s $serial shell 'ps -A -o UID,PID,NAME'
    if($LASTEXITCODE -or !($rows -match '^\s*\d+\s+\d+\s+')){throw 'Cannot verify Android processes'}
    $left=@(foreach($row in $rows){
        if($row -match '^\s*(\d+)\s+\d+\s+(\S+)' -and
           ($Matches[1] -in $uids -or $Matches[2].Split(':')[0] -in $targets)){$row}
    })
    if($left.Count){$clean=0;continue}
    $clean++
    if($clean -ge 2){
        if((Get-NmdCoreProcesses) -ne $coreBefore){
            throw 'Android graphics or system server restarted during cleanup. Next launch blocked. Check crash logs.'
        }
        if(!$Keep){
            'nmdphone: managed apps stopped, no remaining processes'
        }
        return
    }
}
throw "Could not confirm two clean process samples. Remaining: $($left -join ', ')"
} finally {
    try {if($owned){$gate.ReleaseMutex()}} finally {$gate.Dispose()}
}
