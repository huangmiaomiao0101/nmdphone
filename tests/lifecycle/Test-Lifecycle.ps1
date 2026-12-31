#requires -Version 7.0
# Run with pwsh -NoProfile -File tests/lifecycle/Test-Lifecycle.ps1.
# Use Git for Windows awk for the Android filter. No WSL, Docker or ADB clients run.
$ErrorActionPreference='Stop'
$root=Split-Path (Split-Path $PSScriptRoot)
$fixture=Join-Path ([IO.Path]::GetTempPath()) ('nmdphone-test-'+[guid]::NewGuid().ToString('N'))
$build=Join-Path $fixture 'external build'
$profileDir=Join-Path $fixture 'nmdphone'
$defaultFile=Join-Path $profileDir 'config.psd1'
$external=Join-Path $fixture 'selected.psd1'
$legacy=Join-Path $fixture 'config.local.ps1'
$wifiDir=Join-Path $fixture 'ReDroidWifi\staging'
$wifiFile=Join-Path $wifiDir 'bringup_native_wifi.sh'
$touchDir=Join-Path $fixture 'ReDroidSurface\input'
$touchFile=Join-Path $touchDir 'touch_lifecycle.sh'
$gitRoot=Split-Path (Split-Path (Get-Command git.exe -CommandType Application | Select-Object -First 1).Source)
$awk=Join-Path $gitRoot 'usr\bin\awk.exe'
if(!(Test-Path -LiteralPath $awk -PathType Leaf)){throw 'Install Git for Windows with its bundled awk for the offline filter tests.'}
$fields='NMD_CONFIG','NMD_CONTAINER','NMD_DISTRO','NMD_PORT','NMD_DATA','NMD_IMAGE','NMD_IMAGEID',
        'NMD_NATIVEWIFI','NMD_BUILDDIR','NMD_ADB','NMD_SCRCPY','NMD_JDK','NMD_SDK','NMD_ANDROIDJAR','NMD_D8JAR',
        'LOCALAPPDATA','ANDROID_HOME','ANDROID_SDK_ROOT'
$original=@{}
$script:checks=0
function Assert-True([bool]$Condition,[string]$Reason){
    if(!$Condition){throw "Assertion failed: $Reason"}
    $script:checks++
}
function Assert-Rejected([scriptblock]$Attempt,[string]$Message){
    try {$null=& $Attempt}
    catch {
        if($_.Exception.Message -notlike "*$Message*"){throw}
        $script:checks++
        return
    }
    throw "Expected rejection: $Message"
}

try {
    $null=[IO.Directory]::CreateDirectory($build)
    $null=[IO.Directory]::CreateDirectory($profileDir)
    $null=[IO.Directory]::CreateDirectory($wifiDir)
    foreach($key in $fields){
        $original[$key]=[Environment]::GetEnvironmentVariable($key)
        Remove-Item -LiteralPath "Env:$key" -ErrorAction SilentlyContinue
    }
    $env:LOCALAPPDATA=$fixture
    foreach($file in 'config.example.ps1','ReDroid.ps1'){
        Copy-Item -LiteralPath (Join-Path $root $file) -Destination $fixture
    }
    # Private test mutex. A test can never hold the real device lock.
    $configText=[IO.File]::ReadAllText((Join-Path $root 'Config.ps1'))
    $realLock='Local\nmdphone.ReDroid'
    Assert-True ($configText.Contains($realLock)) 'shared command lock'
    $testLock='Local\nmdphone.Test.'+[guid]::NewGuid().ToString('N')
    [IO.File]::WriteAllText((Join-Path $fixture 'Config.ps1'),$configText.Replace($realLock,$testLock))
    . "$fixture\Config.ps1"
    Assert-True ($serial -ceq '127.0.0.1:16558' -and !$nmd.NativeWifi -and
                 $nmd.BuildDir -eq (Join-Path $fixture 'build')) 'public defaults'
    [IO.File]::WriteAllText($legacy,"@{ Port=19101 }")
    Assert-True ((Read-NmdConfiguration).Port -eq 19101) 'legacy file fallback'
    [IO.File]::WriteAllText($legacy,"throw 'Legacy config ran despite selection of a data file'")
    [IO.File]::WriteAllText($defaultFile,"@{ Port=19102 }")
    Assert-True ((Read-NmdConfiguration).Port -eq 19102) 'external default replaces legacy script'
    $env:NMD_CONFIG=$external
    Assert-Rejected {Read-NmdConfiguration} 'Missing nmdphone configuration'
    foreach($invalid in @(
        @("@{ Prt=19103 }",'Unknown nmdphone'),
        @("@{ Port=123 }",'Invalid nmdphone'),
        @("@{ NativeWifi='false' }",'Boolean'),
        @("@{ ImageId='sha256:wrong' }",'Invalid nmdphone'),
        @("@{ Data='/data/../other' }",'Invalid nmdphone'),
        @("@{ Image=@('unexpected') }",'Invalid nmdphone')
    )){
        [IO.File]::WriteAllText($external,$invalid[0])
        Assert-Rejected {Read-NmdConfiguration} $invalid[1]
    }
    $fixtureImage='sha256:'+('b'*64)
    [IO.File]::WriteAllText($external,"@{ ImageId='$fixtureImage'; Port=19103; Container='fixture'; Data='/opt/fixture/data'; Adb='fixture-adb'; NativeWifi=`$true }")
    Assert-True ((Read-NmdConfiguration).Port -eq 19103) 'explicit data file'
    $env:NMD_PORT='19104'
    $env:NMD_BUILDDIR=$build
    $env:NMD_NATIVEWIFI='invalid'
    Assert-Rejected {Read-NmdConfiguration} 'NMD_NATIVEWIFI'
    $env:NMD_NATIVEWIFI='false'
    . "$fixture\ReDroid.ps1"
    Assert-True ($serial -ceq '127.0.0.1:19104' -and !$nmd.NativeWifi -and $dexFile -eq (Join-Path $build 'classes.dex')) 'typed environment overrides'
    Assert-True ((Invoke-NmdLocked {Invoke-NmdLocked {'nested'}}) -ceq 'nested') 'synchronous re-entry'
    Assert-Rejected {Invoke-NmdLocked {throw 'test unlock'}} 'test unlock'
    Assert-True ((Invoke-NmdLocked {'released'}) -ceq 'released') 'unlock after exception'

    [IO.File]::WriteAllText($dexFile,'synthetic offline fixture')
    [IO.File]::WriteAllText("$fixture\ReDroid-Close.ps1",'Invoke-NmdLocked { $sim.Log.Add("close"); if($sim.CloseError){throw "fixture cleanup failed"} }')
    $localDigest=Get-NmdLocalHash
    $fixtureId='a'*64
    $normalCore="1`nService package: found`nService activity: found`nService SurfaceFlinger: found"
    $sim=@{
        Online=$false; State='exited'; Live='fixture'; Marker='fixture'; Digest=$localDigest
        Core=$normalCore; Log=[Collections.Generic.List[string]]::new()
    }
    function Resolve-NmdTool { 'fixture-adb' }
    function Start-NmdWatcher { $sim.Log.Add('watch') }
    function Disconnect-NmdDevice { $sim.Log.Add('disconnect') }
    function Invoke-Client($File,[string[]]$Arguments,$Seconds=8,[switch]$Probe){
        $cmd=$Arguments -join ' '
        if($File -eq 'wsl.exe'){
            if($cmd -eq '--list --running --quiet'){
                $sim.Log.Add('running?')
                if($sim.Online){return $nmd.Distro}
                return ''
            }
            if(($Arguments[0..4] -join ' ') -cne "-d $($nmd.Distro) -u root --exec"){throw 'unexpected distro'}
            $cmd=$Arguments[5..($Arguments.Count-1)] -join ' '
            switch -Wildcard ($cmd){
                'true' {$sim.Log.Add('wake'); $sim.Online=$true; return}
                'docker container inspect *' {
                    $sim.Log.Add('inspect')
                    if($Arguments[-1] -cne 'fixture'){throw 'unexpected container name'}
                    $row="$fixtureId /fixture $fixtureImage 1 bind /opt/fixture/data /data true 1 5555/tcp 127.0.0.1:19104 $($sim.State) $($nmd.Image) [`"androidboot.maord=$($sim.Marker)`"]"
                    if($sim.Substitute){return $row.Replace($sim.Substitute[0],$sim.Substitute[1])}
                    return $row
                }
                'sh -c *check-dex*' {
                    $sim.Log.Add('hash')
                    if($Arguments[-1] -cne '/opt/fixture/data/local/tmp/MaoNodes.dex'){throw 'unexpected mount'}
                    if($sim.Digest -ceq 'missing'){return 'missing'}
                    return "$($sim.Digest)  $($Arguments[-1])"
                }
                "docker exec $fixtureId getprop ro.boot.maord" {$sim.Log.Add('marker'); return $sim.Live}
                "docker exec $fixtureId sh -c *" {$sim.Log.Add('core'); return $sim.Core}
                "docker exec $fixtureId /system/bin/sh -c *" {
                    $sim.Log.Add('connectivity')
                    if($Arguments[-1] -cnotmatch "(?s)^/system/bin/dumpsys connectivity \| /system/bin/awk '(.*)'\z"){
                        throw 'unexpected connectivity probe'
                    }
                    # Run the exact production filter against synthetic input only.
                    [IO.File]::WriteAllText("$fixture\route.awk",$Matches[1])
                    [IO.File]::WriteAllText("$fixture\route.fixture",$sim.Route)
                    if($sim.NextRoute){$sim.Route=$sim.NextRoute; $sim.NextRoute=$null}
                    $sim.Filtered=& $awk -f "$fixture\route.awk" "$fixture\route.fixture"
                    if($LASTEXITCODE){throw 'invalid route filter'}
                    return $sim.Filtered
                }
                "docker start $fixtureId" {$sim.Log.Add('start'); $sim.State='running'; return}
                "docker stop -t 20 $fixtureId" {$sim.Log.Add('stop'); $sim.State='exited'; return}
                'sync -f /opt/fixture/data' {$sim.Log.Add('sync'); return}
                'wslpath -a -u *' {
                    $sim.Log.Add('wslpath')
                    if($Arguments[-1] -like '*touch_lifecycle.sh'){return '/fixture/touch.sh'}
                    return '/fixture/wifi.sh'
                }
                'bash /fixture/touch.sh * --container fixture' {
                    $sim.Log.Add('touch:'+$Arguments[7])
                    if($sim.TouchExit){
                        $failure=[InvalidOperationException]::new('fixture touch failure')
                        $failure.Data['ExitCode']=$sim.TouchExit
                        throw $failure
                    }
                    return
                }
                'bash /fixture/wifi.sh * --container fixture --adb-port 19104' {
                    $sim.Log.Add($Arguments[7])
                    if($sim.WifiExit -eq 99){throw [TimeoutException]::new()}
                    if($sim.WifiExit){
                        $failure=[InvalidOperationException]::new('fixture Wi-Fi failure')
                        $failure.Data['ExitCode']=$sim.WifiExit
                        throw $failure
                    }
                    return
                }
            }
        } elseif($File -eq 'fixture-adb'){
            if($cmd -ceq "connect $serial"){$sim.Log.Add('connect'); return}
            if(($Arguments[0..1] -join ' ') -cne "-s $serial"){throw 'unexpected ADB target'}
            $sim.Log.Add('adb')
            switch -Wildcard ($Arguments[2..($Arguments.Count-1)] -join ' '){
                'shell getprop ro.boot.maord' {
                    if($sim.OfflineOnce){$sim.OfflineOnce=$false; return ''}
                    return $sim.Live
                }
                'shell getprop sys.boot_completed*' {return $sim.Core}
                'shell test ! -L *' {
                    if($Arguments[-1] -like "*.new.*"){
                        if($sim.BadStage){return 'missing'}
                        return "$localDigest  $($sim.Stage)"
                    }
                    if($sim.Digest -ceq 'missing'){return 'missing'}
                    return "$($sim.Digest)  $remoteDex"
                }
                'push *' {$sim.Log.Add('push'); $sim.Stage=$Arguments[-1]; return}
                'shell chmod 400 *' {$sim.Log.Add('install'); $sim.Digest=$localDigest; return}
                'shell rm -f *' {$sim.Log.Add('discard'); return}
            }
        }
        throw "Unexpected offline client call: $File $cmd"
    }

    $null=Invoke-NmdLifecycle Status
    Assert-Rejected {Invoke-NmdLifecycle Preflight} 'offline'
    $null=Invoke-NmdLifecycle Stop
    Assert-True (($sim.Log -join ',') -ceq 'running?,running?,running?') 'offline only lists running distributions'
    $sim.Online=$true
    $sim.Log.Clear()
    $summary=Invoke-NmdLifecycle Preflight
    Assert-True ($summary -contains 'Control: matching' -and ($sim.Log -join ',') -ceq 'running?,inspect,hash') 'stopped read-only preflight'
    foreach($mismatch in @(
        @('/fixture ','/wrong '),
        @($fixtureImage,'sha256:'+('c'*64)),
        @($nmd.Image,'other:tag'),
        @('/opt/fixture/data ','/opt/different/data '),
        @('/data true ','/data false '),
        @('127.0.0.1:19104','0.0.0.0:19104'),
        @('127.0.0.1:19104','127.0.0.1:19105'),
        @('1 5555/tcp','2 5555/tcp')
    )){
        $sim.Substitute=$mismatch
        $sim.Log.Clear()
        foreach($mode in 'Preflight','Start','Stop','Deploy'){
            Assert-Rejected {Invoke-NmdLifecycle $mode} 'Unexpected container identity'
        }
        Assert-True (!($sim.Log -match '^(start|stop|close|push|adb|sync)$')) 'wrong target blocked before device actions'
    }
    $sim.Substitute=$null
    $sim.Marker='wrong'
    Assert-Rejected {Invoke-NmdLifecycle Start} 'Android boot marker'
    $sim.Marker='fixture'
    $sim.Digest='d'*64
    $sim.Log.Clear()
    Assert-Rejected {Invoke-NmdLifecycle Start} 'DEX is different'
    Assert-True (!($sim.Log -match '^(start|push|install)$')) 'different DEX is preserved before boot'
    $sim.Digest='missing'
    Assert-Rejected {Invoke-NmdLifecycle Start} 'DEX is missing'
    Assert-Rejected {Invoke-NmdLifecycle Deploy -AllowDeploy} 'requires a running'
    $null=Invoke-NmdLifecycle Start -AllowDeploy
    Assert-True ($sim.Digest -ceq $localDigest -and $sim.Log.Contains('install')) 'explicit initial deployment'
    $sim.Log.Clear()
    $null=Invoke-NmdLifecycle Start
    Assert-True (!($sim.Log -match '^(start|push|install)$')) 'matching DEX reused'
    $sim.Live='wrong'
    foreach($mode in 'Preflight','Start','Stop','Deploy'){
        Assert-Rejected {Invoke-NmdLifecycle $mode} 'Unexpected'
    }
    $sim.Live='fixture'
    $sim.Log.Clear()
    $sim.Core='0'
    $summary=Invoke-NmdLifecycle Status
    Assert-True ($summary -contains 'Android booting or core services unavailable' -and !$sim.Log.Contains('adb')) 'core check without ADB'
    $sim.Core=$normalCore
    $sim.BadStage=$true
    $sim.Digest='d'*64
    Assert-Rejected {Invoke-NmdLifecycle Deploy -AllowDeploy} 'Staged control DEX'
    Assert-True (!$sim.Log.Contains('install') -and $sim.Log.Contains('discard')) 'bad staging file discarded'
    $sim.BadStage=$false
    $null=Invoke-NmdLifecycle Deploy -AllowDeploy
    Assert-True ($sim.Log.Contains('install') -and $sim.Digest -ceq $localDigest) 'verified update'
    $sim.Log.Clear()
    $nmd.NativeWifi=$true
    Assert-Rejected {Invoke-NmdLifecycle Start} 'bringup_native_wifi.sh is missing'
    Assert-True (!$sim.Log.Count) 'missing Wi-Fi helper fails before startup'
    [IO.File]::WriteAllText($wifiFile,'# placeholder')
    $wifiRoute=@'
Active default network: 101
Current Networks:
  NetworkAgentInfo{network{1010} lp{{InterfaceName: wlan0}} nc{[ Transports: WIFI Capabilities: INTERNET&VALIDATED ]}}
  NetworkAgentInfo{network{10} lp{{InterfaceName: eth0}} nc{[ Transports: ETHERNET Capabilities: INTERNET&VALIDATED ]} underlying network{101}}
  NetworkAgentInfo{network{101} lp{{InterfaceName: wlan0}} nc{[ Transports: WIFI Capabilities: INTERNET&VALIDATED&TRUSTED SSID: fixture-private ]}}
Network Requests:
  NetworkRequest [ Transports: WIFI Capabilities: INTERNET&VALIDATED ]
'@
    $ethernetRoute=$wifiRoute.Replace('default network: 101','default network: 10')
    $sim.Route=$wifiRoute
    foreach($status in @(@(0,'healthy'),@(1,'unhealthy'),@(2,'inactive'),@(4,'prerequisites'),@(99,'timed out'))){
        $sim.WifiExit=$status[0]
        $summary=Invoke-NmdLifecycle Status
        Assert-True (($summary -join ' ') -like "*$($status[1])*") 'independent network report'
    }
    $sim.WifiExit=0
    $sim.Log.Clear()
    $summary=Invoke-NmdLifecycle Preflight 3>&1
    Assert-True ($summary -contains 'Android default network: wlan0 validated' -and $sim.Filtered -ceq 'wlan0 validated') 'validated active Wi-Fi only'
    Assert-True (@($sim.Log -eq 'connectivity').Count -eq 1 -and !$sim.Log.Contains('adb')) 'preflight checks once without ADB'
    foreach($case in @(
        @($ethernetRoute,'eth0 validated'),
        @($wifiRoute.Replace('VALIDATED&TRUSTED','NOT_VALIDATED&TRUSTED'),'wlan0 unvalidated'),
        @($wifiRoute.Replace('Transports: WIFI','Transports: VPN|WIFI'),'wlan0 unconfirmed'),
        @($wifiRoute.Replace('InterfaceName: wlan0','InterfaceName: private0'),'other validated'),
        @($wifiRoute.Replace('default network: 101','default network: 1'),'unknown'),
        @('Active default network: none','none')
    )){
        $sim.Route=$case[0]
        $sim.Log.Clear()
        $summary=Invoke-NmdLifecycle Status 3>&1
        Assert-True ($summary -contains 'Native Wi-Fi link: healthy' -and $summary -contains "Android default network: $($case[1])") 'link and active network are independent'
        Assert-True (@($summary | Where-Object {$_ -is [Management.Automation.WarningRecord]}).Count -eq 1) 'nonvalidated default warning'
        Assert-True (@($sim.Log -eq 'connectivity').Count -eq 1 -and !$sim.Log.Contains('--apply')) 'single read-only status query'
        Assert-True ((($summary+$sim.Filtered) -join ' ') -notmatch 'fixture-private|private0|network\{|SSID') 'no network identifiers outside Android'
    }
    $sim.Route=$ethernetRoute
    $sim.NextRoute=$wifiRoute
    $sim.Log.Clear()
    $sim.OfflineOnce=$true
    $summary=Invoke-NmdLifecycle Start 3>&1
    Assert-True ($sim.Log.Contains('connect') -and $sim.Log.Contains('--apply')) 'retry only the selected serial before Wi-Fi setup'
    Assert-True (@($sim.Log -eq 'connectivity').Count -eq 2 -and $summary -contains 'Android default network: wlan0 validated') 'wait for Android to switch the default after association'
    $sim.Route=$ethernetRoute
    $sim.Log.Clear()
    $summary=Invoke-NmdLifecycle Start 3>&1
    Assert-True ($summary -contains 'Android default network: eth0 validated' -and $summary -contains "fixture control ready on $serial") 'persistent Ethernet default leaves local controls usable'
    Assert-True (@($summary | Where-Object {$_ -is [Management.Automation.WarningRecord]}).Count -eq 1 -and @($sim.Log -eq '--apply').Count -eq 1) 'warn without reconfiguring Wi-Fi'
    $sim.Log.Clear()
    $sim.CloseError=$true
    Assert-Rejected {Invoke-NmdLifecycle Stop} 'fixture cleanup failed'
    Assert-True (!($sim.Log -match '^(sync|stop|--rollback)$')) 'no shutdown after failed cleanup'
    $sim.CloseError=$false
    $sim.Log.Clear()
    $null=Invoke-NmdLifecycle Stop
    $events=($sim.Log -match '^(close|sync|stop|--rollback|disconnect)$') -join ','
    Assert-True ($events -ceq 'close,sync,stop,--rollback,disconnect') 'stop order and re-entrant cleanup'
    $sim.Log.Clear()
    $null=Invoke-NmdLifecycle Stop
    Assert-True ($sim.Log.Contains('--rollback') -and !$sim.Log.Contains('stop')) 'repeat Stop releases stale network state only'
    # Verify optional virtual touch lifecycle hooks when touch_lifecycle.sh is present.
    $null=[IO.Directory]::CreateDirectory($touchDir)
    [IO.File]::WriteAllText($touchFile,'# placeholder')
    $sim.Route=$wifiRoute
    $sim.TouchExit=0
    $sim.Log.Clear()
    $summary=Invoke-NmdLifecycle Start 3>&1
    Assert-True ($sim.Log.Contains('touch:--apply') -and $summary -contains 'Virtual touch: ready (fts_ts)') 'virtual touch brought up on Start'
    $sim.Log.Clear()
    $summary=Invoke-NmdLifecycle Status 3>&1
    Assert-True ($sim.Log.Contains('touch:--status') -and $summary -contains 'Virtual touch: healthy (fts_ts)') 'virtual touch reported on Status'
    $sim.Log.Clear()
    $null=Invoke-NmdLifecycle Stop
    Assert-True ($sim.Log.Contains('touch:--rollback') -and $sim.Log.Contains('--rollback')) 'virtual touch torn down on Stop'
    "lifecycle: $script:checks checks passed"
} finally {
    foreach($key in $original.Keys){
        if($null -eq $original[$key]){Remove-Item -LiteralPath "Env:$key" -ErrorAction SilentlyContinue}
        else {[Environment]::SetEnvironmentVariable($key,$original[$key])}
    }
    foreach($file in 'config.local.ps1','Config.ps1','config.example.ps1','ReDroid.ps1','ReDroid-Close.ps1','selected.psd1',
                    'nmdphone\config.psd1','external build\classes.dex','ReDroidWifi\staging\bringup_native_wifi.sh',
                    'ReDroidSurface\input\touch_lifecycle.sh','route.awk','route.fixture'){
        [IO.File]::Delete((Join-Path $fixture $file))
    }
    foreach($folder in $build,$profileDir,$wifiDir,(Join-Path $fixture 'ReDroidWifi'),$touchDir,(Join-Path $fixture 'ReDroidSurface'),$fixture){
        if([IO.Directory]::Exists($folder)){[IO.Directory]::Delete($folder)}
    }
}
