#requires -Version 7.0
$nmd=& "$PSScriptRoot\config.example.ps1"
$localFile=Join-Path $PSScriptRoot 'config.local.ps1'
if(Test-Path -LiteralPath $localFile){
    $overrides=& $localFile
    if($overrides -isnot [hashtable]){throw 'config.local.ps1 must return one hashtable'}
    foreach($key in $overrides.Keys){$nmd[$key]=$overrides[$key]}
}
foreach($key in 'Container','Port','Data','Distro','Image','ImageId','Adb','Scrcpy','Jdk','Sdk','AndroidJar','D8Jar'){
    $v=[Environment]::GetEnvironmentVariable('NMD_'+$key.ToUpperInvariant())
    if($v){$nmd[$key]=$v}
}
if($nmd.Container -cnotmatch '^[a-z][a-z0-9]{0,31}$' -or $nmd.Distro -notmatch '^[a-z0-9][a-z0-9._-]*$' -or
   $nmd.Data -cnotmatch '^(/[a-zA-Z0-9_][a-zA-Z0-9_.-]*)+$' -or $nmd.Port -notmatch '^\d{1,5}$' -or
   [int]$nmd.Port -lt 1024 -or [int]$nmd.Port -gt 65535 -or ($nmd.ImageId -and $nmd.ImageId -cnotmatch '^sha256:[a-f0-9]{64}$')){
    throw 'Invalid nmdphone configuration'
}
function Resolve-NmdTool([string]$PathOrCommand,[string]$Fallback){
    if(!$PathOrCommand){$PathOrCommand=$Fallback}
    if(Test-Path -LiteralPath $PathOrCommand -PathType Leaf){return (Get-Item -LiteralPath $PathOrCommand).FullName}
    (Get-Command -Name $PathOrCommand -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
}
$expected=$nmd.Container
$serial="127.0.0.1:$([int]$nmd.Port)"
$sdk=$nmd.Sdk ?? $env:ANDROID_HOME ?? $env:ANDROID_SDK_ROOT
$adbPath=$nmd.Adb
if(!$adbPath -and $sdk -and (Test-Path -LiteralPath "$sdk\platform-tools\adb.exe")){$adbPath="$sdk\platform-tools\adb.exe"}
$adb=if($adbPath){$adbPath}else{'adb.exe'}
