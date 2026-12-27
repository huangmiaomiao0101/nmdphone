#requires -Version 7.0
function Read-NmdConfiguration {
    $settings=& "$PSScriptRoot\config.example.ps1"
    $fields='Container','Distro','Port','Data','Image','ImageId','BuildDir','NativeWifi','WifiSsid',
            'Adb','Scrcpy','Jdk','Sdk','AndroidJar','D8Jar'
    # A selected data file replaces the legacy executable overrides completely.
    $file=$env:NMD_CONFIG
    $explicit=$null -ne $file
    if(!$explicit -and $env:LOCALAPPDATA){$file=Join-Path $env:LOCALAPPDATA 'nmdphone\config.psd1'}
    $legacy=Join-Path $PSScriptRoot 'config.local.ps1'
    $overrides=@{}
    if($explicit -or ($file -and (Test-Path -LiteralPath $file -ErrorAction Stop))){
        if(!$file -or !(Test-Path -LiteralPath $file -PathType Leaf -ErrorAction Stop)){
            throw 'Missing nmdphone configuration. Check NMD_CONFIG.'
        }
        if([IO.Path]::GetExtension($file) -ne '.psd1'){throw 'NMD_CONFIG must select a .psd1 data file'}
        $overrides=Import-PowerShellDataFile -LiteralPath $file -ErrorAction Stop
    } elseif(Test-Path -LiteralPath $legacy -PathType Leaf -ErrorAction Stop){
        $overrides=& $legacy
    }
    if($overrides -isnot [hashtable]){throw 'nmdphone configuration must contain one hashtable'}
    foreach($key in $overrides.Keys){
        if($key -isnot [string] -or $key -notin $fields){throw "Unknown nmdphone configuration field: $key"}
        $settings[$key]=$overrides[$key]
    }
    foreach($key in $fields){
        $value=[Environment]::GetEnvironmentVariable('NMD_'+$key.ToUpperInvariant())
        if($null -eq $value){continue}
        if($key -eq 'NativeWifi'){
            if($value -notin 'true','false','1','0'){throw 'NMD_NATIVEWIFI must be true, false, 1 or 0'}
            $value=$value -in 'true','1'
        }
        $settings[$key]=$value
    }
    foreach($key in $settings.Keys){
        $value=$settings[$key]
        if($key -eq 'NativeWifi'){
            if($value -isnot [bool]){throw 'NativeWifi must be a Boolean'}
        } elseif($key -ne 'Port' -or $value -isnot [int]){
            if($value -isnot [string] -or [string]::IsNullOrWhiteSpace($value) -or $value -match '[\x00-\x1f]'){
                throw "Invalid nmdphone configuration field: $key"
            }
        }
    }
    if($settings.Container -cnotmatch '^[a-z][a-z0-9]{0,31}\z' -or
       $settings.Distro -cnotmatch '^[a-zA-Z0-9][a-zA-Z0-9._-]*\z' -or
       $settings.Data -cnotmatch '^(/[a-zA-Z0-9_][a-zA-Z0-9_.-]*)+\z' -or
       $settings.Port -notmatch '^[0-9]{1,5}\z' -or [int]$settings.Port -lt 1024 -or [int]$settings.Port -gt 65535 -or
       $settings.Image -cnotmatch '^[a-zA-Z0-9][a-zA-Z0-9._:/@-]*\z' -or
       ($settings.ImageId -and $settings.ImageId -cnotmatch '^sha256:[a-f0-9]{64}\z') -or
       ($settings.WifiSsid -and $settings.WifiSsid -cnotmatch '^[A-Za-z0-9_.-]{1,32}\z')){
        throw 'Invalid nmdphone container, distribution, data mount, port or image configuration'
    }
    $settings.Port=[int]$settings.Port
    $settings.BuildDir=[IO.Path]::GetFullPath($settings.BuildDir,$PSScriptRoot)
    $settings
}

function Resolve-NmdTool([string]$PathOrCommand,[string]$Fallback){
    if(!$PathOrCommand){$PathOrCommand=$Fallback}
    if(Test-Path -LiteralPath $PathOrCommand -PathType Leaf){return (Get-Item -LiteralPath $PathOrCommand).FullName}
    (Get-Command -Name $PathOrCommand -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
}

# Synchronous nested scripts on the same thread may enter again. Never wait
# behind a different task and replay an operation against a changed screen.
function Invoke-NmdLocked([Parameter(Mandatory)][scriptblock]$Operation){
    $mutex=[Threading.Mutex]::new($false,'Local\nmdphone.ReDroid')
    $acquired=$false
    try {
        try {$acquired=$mutex.WaitOne(0)}
        catch [Threading.AbandonedMutexException] {$acquired=$true}
        if(!$acquired){throw 'nmdphone busy. Another operation holds the device lock.'}
        & $Operation
    } finally {
        try {if($acquired){$mutex.ReleaseMutex()}} finally {$mutex.Dispose()}
    }
}

$nmd=Read-NmdConfiguration
$expected=$nmd.Container
$serial="127.0.0.1:$($nmd.Port)"
$sdk=$nmd.Sdk ?? $env:ANDROID_HOME ?? $env:ANDROID_SDK_ROOT
$adbPath=$nmd.Adb
if(!$adbPath -and $sdk -and (Test-Path -LiteralPath "$sdk\platform-tools\adb.exe")){$adbPath="$sdk\platform-tools\adb.exe"}
$adb=if($adbPath){$adbPath}else{'adb.exe'}
