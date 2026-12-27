# PowerShell 7. Start or resume an app without taking screenshots or accepting prompts.
param([Parameter(Mandatory)][ValidateSet('xhs','heybox','douyin','jd','taobao','pdd')][string]$App,
      [ValidateRange(0,120)][int]$CheckSeconds=0,
      [switch]$Unified,
      [ValidateRange(1,2147483647)][int]$PreviousPid)
$ErrorActionPreference='Stop'
. "$PSScriptRoot\Config.ps1"
$operation={
$android='dy'
$device=$expected
$pkg=(Import-PowerShellDataFile -LiteralPath "$PSScriptRoot\Apps.psd1")[$App]
# Do not reapply system settings when the expected local device is already ready.
$marker=(& $adb -s $serial shell getprop ro.boot.maord 2>$null)
if($marker -and $marker -ne $expected){throw 'Wrong Android device'}
function Start-TargetAndroidActivity {
    $null=& $adb -s $serial shell am start -a android.intent.action.MAIN -c android.intent.category.LAUNCHER -f 0x10200000 -n $component
    if($LASTEXITCODE){throw 'Launch failed'}
}
function Get-TargetMainPid {
    # A forked helper can keep the app name after its parent has died.
    $rows=& $adb -s $serial shell 'ps -A -o PID,PPID,STAT,NAME'
    if($LASTEXITCODE){throw 'Cannot inspect Android processes'}
    $zygotes=@(foreach($row in $rows){
        if($row -match '^\s*(\d+)\s+\d+\s+\S+\s+zygote(?:64)?\s*$'){$Matches[1]}
    })
    if(!$zygotes.Count -and $App -notin 'jd','taobao'){throw 'Cannot verify Android process ancestry'}
    foreach($row in $rows){
        if($row -match '^\s*(\d+)\s+(\d+)\s+(\S+)\s+(\S+)\s*$' -and $Matches[4] -eq $pkg -and $Matches[2] -in $zygotes){
            $state=$Matches[3]
            $mainId=$Matches[1]
            if($state -cmatch '^[TZ]'){throw "App process $mainId suspended or dead ($state)"}
            # A lower-case t can be a transient tracing stop. Do not relaunch.
            if($state -cmatch '^t'){return}
            return $mainId
        }
    }
}
function Get-TargetFault {
    # Match only the main package. WebView workers can exit during normal startup.
    $lines=& $adb -s $serial shell dumpsys activity exit-info $pkg
    if($LASTEXITCODE -and $App -in 'xhs','douyin'){throw 'Cannot inspect exit history'}
    $entry=$null
    foreach($line in $lines){
        if($line -match '^\s*ApplicationExitInfo #'){$entry=$null}
        if($line -match '^\s*timestamp=(.+?) pid=(\d+) '){$entry=$Matches[0].Trim()}
        if($entry -and $line.TrimStart().StartsWith("process=$pkg reason=")){
            if($line -match 'reason=(4|5|6) \((.+?)\) subreason=.* status=(\d+)'){
                return "$entry $($Matches[2]) status=$($Matches[3])"
            }
            return
        }
    }
}
function Wait-XhsHome([string]$ExitRecord){
    $wait=[Diagnostics.Stopwatch]::StartNew()
    $stable=0
    do {
        if((& $adb -s $serial shell getprop ro.boot.maord) -ne $expected -or
           (Get-TargetMainPid) -or (Get-TargetFault) -ne $ExitRecord){
            throw 'XHS device, PID or exit changed. No retry.'
        }
        $now=@(& $adb -s $serial shell 'dumpsys window | grep mCurrentFocus')
        if($now.Count -ne 1){throw 'Ambiguous focus. No retry.'}
        if($now[0] -match 'mCurrentFocus=null\s*$'){$stable=0}
        elseif($now[0] -match 'mCurrentFocus=Window.* com\.android\.launcher3/'){$stable++}
        else{throw 'Not on Home. No retry.'}
        if($wait.Elapsed.TotalSeconds -gt 12){break}
        if($stable -eq 3){return}
        Start-Sleep -Milliseconds ([Math]::Clamp(12000L-$wait.ElapsedMilliseconds,0L,1250L))
    } while($wait.Elapsed.TotalSeconds -lt 12)
    throw 'Home did not stabilize within 12 seconds. No retry.'
}
function Read-TargetNodes {
    # For timed checks only, prefer the known search button over a full feed walk.
    if($CheckSeconds -and $App -eq 'heybox'){
        $probe=& "$PSScriptRoot\MaoNodes.ps1" -Device $device -App $App -Steps @(@{op='find';id='iv_home_search';waitMs=300})
        if(($probe|ConvertFrom-Json).count -eq 1){return $probe}
    }
    & "$PSScriptRoot\MaoNodes.ps1" -Device $device -App $App -Steps @(@{op='list';waitMs=900})
}
function Assert-TargetForeground {
    param([string]$ExpectedPid)
    # Activity transitions can briefly leave focus null. Never replay the launch.
    for($attempt=0;$attempt -lt 6;$attempt++){
        $active=(& $adb -s $serial shell 'dumpsys window | grep mCurrentFocus=' | Select-Object -Last 1)
        if($LASTEXITCODE){throw 'Unable to inspect window focus'}
        if($active -and $active -notmatch 'mCurrentFocus=null\s*$'){break}
        if($attempt -lt 5){Start-Sleep -Milliseconds 250}
    }
    if($active -and $active.Contains("$pkg/")){return}
    if((Get-TargetMainPid) -ne $ExpectedPid){throw "$App process changed. $(Get-TargetFault)"}
    if($active -match 'com\.taobao\.taobao/[^ ]*\.ContainerActivity'){
        throw "Taobao opened a verification window. $App PID $ExpectedPid is still running. No action replayed."
    }
    throw "$App PID $ExpectedPid is still running but lost foreground. $active"
}
function Assert-UsablePage {
    param($Tree)
    if($App -notin 'jd','taobao'){return}
    if(@($Tree.nodes | Where-Object { $_.class -match 'WebView' }).Count -and
       (@($Tree.nodes.text)+@($Tree.nodes.desc)) -match '^\s*(访问被拒绝|拒绝访问|访问受限|Access Denied)[！!。\s]*$'){
        throw "$App access denied in WebView. No retry or login submitted."
    }
}
function Test-PageContent($Tree){
    if(!$Tree.nodes.Count){return $false}
    if(!$managedRead -or 'iv_home_search' -in $Tree.nodes.id -or $true -in $Tree.nodes.editable){return $true}
    $labels=(@($Tree.nodes.text)+@($Tree.nodes.desc)) -join ' '
    if($labels -match '跳过|广告'){$labels=$labels -replace '[·（）()\s]|[0-9]{1,2}\s*(秒|s)?',''}
    return ($labels -replace '拼多多|抖音|小红书|小黑盒|加载中|正在加载|跳过|广告|[\s.…]','').Length -gt 0
}
if($PreviousPid){
    if($App -ne 'douyin' -or $CheckSeconds -or !$marker){throw 'Use -PreviousPid alone with douyin on a running nmdphone'}
    $current=Get-TargetMainPid
    $fault=if($current -ne "$PreviousPid"){Get-TargetFault}
    if($fault -notlike "*pid=$PreviousPid *"){$fault=$null}
    $status=if(!$current){'absent'}elseif($current -eq "$PreviousPid"){'samePid'}else{'changedPid'}
    [pscustomobject]@{app=$App;previousPid=$PreviousPid;pid=$current;status=$status;previousFault=$fault}
    return
}
if(!$marker -or (& $adb -s $serial shell getprop sys.boot_completed 2>$null) -ne '1'){
    $null=& "$PSScriptRoot\ReDroid.ps1" Start -Android $android
}
$component=& $adb -s $serial shell cmd package resolve-activity --brief $pkg | Select-Object -Last 1
if(!$component -or !$component.StartsWith("$pkg/")){
    $packageService=& $adb -s $serial shell service check package
    if($packageService -ne 'Service package: found'){throw 'Android package service unavailable. Check ReDroid.ps1 Status.'}
    throw "Cannot resolve launcher for $pkg"
}
& "$PSScriptRoot\ReDroid-Close.ps1" -Keep $App
$managedRead=$App -notin 'jd','taobao'
$baselineFault=Get-TargetFault
$observedMain=if($managedRead){Get-TargetMainPid}
$coldXhs=$App -eq 'xhs' -and !$observedMain
$settle=$App -in 'pdd','douyin' -and !$observedMain
$coldTaobao=$App -eq 'taobao' -and !(Get-TargetMainPid)
Start-TargetAndroidActivity
$timer=[Diagnostics.Stopwatch]::StartNew()
$dismissed=$false
$retried=$false
do {
    Start-Sleep -Milliseconds 750
    $focus=(& $adb -s $serial shell 'dumpsys window | grep mCurrentFocus' | Select-Object -Last 1)
    if($coldXhs -and ($focus -match 'Login|Register|OfflineRemind|Verify|Captcha' -or
       ($focus -and !$focus.Contains("$pkg/") -and $focus -notmatch 'com\.android\.launcher3/|mCurrentFocus=null\s*$'))){
        $coldXhs=$false
    }
    # A permission dialog can outlive its caller. Resolve it before checking the
    # previous process's exit record. Only resume once after an orphan returns Home.
    if(!$dismissed -and $focus -match 'com.android.permissioncontroller/.*GrantPermissionsActivity'){
        $top=(& $adb -s $serial shell 'dumpsys activity activities | grep launchedFromUid' | Select-Object -First 1) -join ' '
        if($top.Contains("launchedFromPackage=$pkg ")){
            $orphan=$App -in 'jd','taobao' -and !$retried -and !(Get-TargetMainPid)
            $closed=& $adb -s $serial shell 'if dumpsys window | grep mCurrentFocus | grep GrantPermissionsActivity >/dev/null; then input keyevent BACK && echo closed; fi'
            if($closed -ne 'closed'){continue}
            $dismissed=$true
            if($orphan){
                Start-Sleep -Milliseconds 850
                $now=& $adb -s $serial shell 'dumpsys window | grep mCurrentFocus=Window'
                if(@($now).Count -eq 1 -and $now -match 'com\.android\.launcher3/' -and !(Get-TargetMainPid)){
                    $retried=$true
                    Start-TargetAndroidActivity
                }
            }
        }
        continue
    }
    if($timer.Elapsed.TotalSeconds -gt 2 -and
       $focus -and !$focus.Contains("$pkg/") -and !(Get-TargetMainPid)){
        $fault=Get-TargetFault
        # Only recover a fresh native startup crash on Home, never a live form
        # or a task removed by the user. Timed tests must report the first fault.
        if($coldTaobao -and !$CheckSeconds -and !$retried -and
           $focus -match 'com\.android\.launcher3/' -and $fault -and
           $fault -ne $baselineFault -and $fault -match 'CRASH\(NATIVE\)' -and
           !$observedMain -and (& $adb -s $serial shell getprop ro.boot.maord) -eq $expected){
            $retried=$true
            $baselineFault=$fault
            Write-Warning "Taobao native startup crash. Retrying the launcher once. $fault"
            Start-TargetAndroidActivity
            $timer.Restart()
            continue
        }
        if($fault -and $fault -ne $baselineFault){
            if(!$coldXhs -or $retried -or $CheckSeconds -or
               ($observedMain -and !$fault.Contains("pid=$observedMain ")) -or
               !$fault.Contains(' ANR ') -or $focus -notmatch 'com\.android\.launcher3/|mCurrentFocus=null\s*$'){
                throw "$App exited on $device. $fault"
            }
            Write-Warning "XHS startup ANR. Checking Home before a single launcher retry. $fault"
            Wait-XhsHome $fault
            $observedMain=$null
            $retried=$true
            $baselineFault=$fault
            Start-TargetAndroidActivity
            $timer.Restart()
            continue
        }
    }
    if(!$focus -or !$focus.Contains("$pkg/")){continue}
    if($focus -match 'LoginDelaySplashActivity|xiaoheihe.SplashActivity'){continue}
    # Cold launches may draw the splash window seconds before the native libraries
    # finish initializing. Never replay a login or verification activity.
    if($coldTaobao -and $focus -notmatch '/com\.taobao\.tao\.welcome\.Welcome[ }]' ){$coldTaobao=$false}
    if($coldTaobao -and !$CheckSeconds -and $timer.Elapsed.TotalSeconds -lt 6){continue}
    $currentMain=Get-TargetMainPid
    if(!$currentMain){
        if($coldXhs){continue}
        if($timer.Elapsed.TotalSeconds -gt 3){throw "Window remains but app process has exited. $(Get-TargetFault)"}
        continue
    }
    if($observedMain -and $observedMain -ne $currentMain){
        throw "$App main process restarted during startup ($observedMain -> $currentMain). $(Get-TargetFault)"
    }
    $observedMain=$currentMain
    try {
        $json=Read-TargetNodes
        $result=$json|ConvertFrom-Json
        if($coldXhs -and ($true -in $result.nodes.clickable -or $true -in $result.nodes.editable)){$coldXhs=$false}
        if(!(Test-PageContent $result)){continue}
        $coldXhs=$false
        Assert-UsablePage $result
    } catch {
        if($_.Exception.Message -notmatch 'different foreground|no accessibility root'){throw}
        continue
    }
    if((Get-TargetMainPid) -ne $observedMain){
        throw "$App main process changed while reading the page. $(Get-TargetFault)"
    }
    if($managedRead){
        Assert-TargetForeground $observedMain
        if($settle){$settle=$false;continue}
        $fault=Get-TargetFault
        if($fault -and $fault -ne $baselineFault){throw "$App failed during startup. $fault"}
    }
    if(!$CheckSeconds -and !$Unified){$json;return}
    # Separate read-only check. Do not retry user actions or assume a login.
    $version=(& $adb -s $serial shell "dumpsys package $pkg | grep versionName=" | Select-Object -First 1) -join ''
    # Some native helpers inherit the package name. Only track the app process.
    $processId=Get-TargetMainPid
    if(!$processId){throw 'Missing app process'}
    if($managedRead -and $observedMain -ne $processId){throw "$App PID changed. $(Get-TargetFault)"}
    if(!$CheckSeconds){$json;return}
    $samples=@($result.nodes.Count)
    $check=[Diagnostics.Stopwatch]::StartNew()
    do {
        Start-Sleep -Seconds ([Math]::Max(0,[Math]::Min(10,$CheckSeconds-$check.Elapsed.TotalSeconds)))
        $state=((& $adb -s $serial shell "ps -p $processId -o STAT,WCHAN,NAME" | Select-Object -Last 1) -join '').Trim()
        if(!$state.EndsWith($pkg)){
            $fault=Get-TargetFault
            if($fault -and $fault.Contains("pid=$processId ")){throw "$App exited on $device. $fault"}
            throw "App process changed. $state"
        }
        if($state -cmatch '^t'){
            Start-Sleep -Milliseconds 300
            $state=((& $adb -s $serial shell "ps -p $processId -o STAT,WCHAN,NAME" | Select-Object -Last 1) -join '').Trim()
            if(!$state.EndsWith($pkg)){throw 'App process exited during observation'}
        }
        if($state -cmatch 'ptrace_stop|^[tTZ]'){throw "Process suspended or dead. Check native crash logs. $state"}
        Assert-TargetForeground $processId
        try {$sample=Read-TargetNodes | ConvertFrom-Json}
        catch {
            if(!$managedRead -or $_.Exception.Message -notmatch 'no accessibility root'){throw}
            $sample=$null
        }
        Assert-UsablePage $sample
        if($managedRead -and !(Test-PageContent $sample)){
            Assert-TargetForeground $processId
            if((Get-TargetMainPid) -ne $processId){throw "$App process changed before reread. $(Get-TargetFault)"}
            $sample=Read-TargetNodes | ConvertFrom-Json
        }
        if(!(Test-PageContent $sample)){throw 'Empty or loading accessibility tree'}
        if($managedRead -and (Get-TargetMainPid) -ne $processId){throw "$App process changed. $(Get-TargetFault)"}
        if($managedRead){Assert-TargetForeground $processId}
        $samples+=$sample.nodes.Count
    } while($check.Elapsed.TotalSeconds -lt $CheckSeconds)
    $labels=(@($sample.nodes.text)+@($sample.nodes.desc)) -join ' '
    $page=if($labels -match '拼图|完成下列验证'){'verification'}
        elseif($labels -match '隐私政策|隐私协议|温馨提示' -and $labels -match '不同意'){'consent'}
        elseif($labels -match '验证并登录|请输入手机号'){'login'}
        elseif($labels -match '首页' -or 'iv_home_search' -in $sample.nodes.id){'homeNavigation'}
        else{'unclassified'}
    $focus=(& $adb -s $serial shell 'dumpsys window | grep mCurrentFocus' | Select-Object -Last 1)
    if(!$focus -or !$focus.Contains("$pkg/")){throw "Foreground changed during check. $focus"}
    if($App -in 'xhs','pdd' -and ($focus -match '\.(DeviceOfflineRemindActivity|RegisterOrLoginActivityV2|LoginActivity)\b' -or
       $labels -match '当前设备已退出登录|账号在其他设备|帐号在其他设备|请重新登录' -or
       ($labels -match '重新登录|登录即表示|登录后发现精彩内容|手机号登录' -and $labels -notmatch '首页|推荐|搜索'))){
        $page='login'
    }
    if($page -eq 'unclassified' -and $focus -match '\.(RegisterOrLoginActivityV2|LoginActivity)\b'){
        $page='login'
    }
    [pscustomobject]@{app=$App;device=$device;version=($version.Trim() -replace '^versionName=','');pid=$processId;nodeCounts=$samples;seconds=[int]$check.Elapsed.TotalSeconds;page=$page;retried=$retried}
    return
} while($timer.Elapsed.TotalSeconds -lt 38)
throw "No usable nodes for $App on $device. Check foreground and crash logs. $focus"
}
Invoke-NmdLocked $operation
