# PowerShell 7. Commands are JSON lines over a single, device-bound ADB stream.
param(
    [Parameter(Mandatory)][ValidateSet('heybox','xhs','douyin','jd','taobao','pdd')][string]$App,
    [Parameter(Mandatory)][hashtable[]]$Steps,
    [ValidateSet('nmdphone')][string]$Device,
    [switch]$Launch
)
$ErrorActionPreference='Stop'
. "$PSScriptRoot\Config.ps1"
if(!$Device){$Device='nmdphone'}
$pkg=@{heybox='com.max.xiaoheihe';xhs='com.xingin.xhs';douyin='com.ss.android.ugc.aweme';jd='com.jingdong.app.mall';taobao='com.taobao.taobao';pdd='com.xunmeng.pinduoduo'}[$App]
if(!$Steps.Count -or $Steps.Count -gt 25){throw 'Supply 1 to 25 steps'}
foreach ($step in $Steps) {
    if($step.op -cnotin 'list','find','click','fill','scroll'){throw 'Unknown operation'}
    if($step.op -ne 'list' -and !$step.id -and !$step.text -and !($step.op -eq 'fill' -and $step.singleEditor) -and !($step.op -in 'scroll','find' -and $step.scrollClass)){throw 'Provide id or text, or scrollClass for a list'}
    if($step.op -eq 'fill' -and !$step.ContainsKey('value')){throw 'Missing value'}
}
& "$PSScriptRoot\ReDroid-Close.ps1" -Exclusive {
if ((& $adb -s $serial shell getprop ro.boot.maord) -ne $expected) {throw 'Wrong ReDroid instance or device offline'}
if ($Launch -and $App -notin 'jd','taobao') {
    $null=& "$PSScriptRoot\ReDroid-Open.ps1" -App $App
} elseif ($Launch) {
    $component=(& $adb -s $serial shell cmd package resolve-activity --brief $pkg | Select-Object -Last 1)
    if(!$component -or !$component.StartsWith("$pkg/")){throw "No launcher for $pkg"}
    & "$PSScriptRoot\ReDroid-Close.ps1" -Keep $App
    $null=& $adb -s $serial shell am start -W -a android.intent.action.MAIN -c android.intent.category.LAUNCHER -f 0x10200000 -n $component
    if($LASTEXITCODE){throw 'Launch failed'}
}
$proc=[Diagnostics.Process]::new()
$si=$proc.StartInfo
$si.FileName=$adb
$si.UseShellExecute=$false
$si.CreateNoWindow=$true
$si.RedirectStandardOutput=$si.RedirectStandardError=$si.RedirectStandardInput=$true
$si.StandardInputEncoding=$si.StandardOutputEncoding=$si.StandardErrorEncoding=[Text.UTF8Encoding]::new($false)
foreach($a in '-s',$serial,'shell','-T',"CLASSPATH=/data/local/tmp/MaoNodes.dex app_process / MaoNodes $pkg"){
    $si.ArgumentList.Add($a)
}
try {
    $null=$proc.Start()
    $errorStream=$proc.StandardError.ReadToEndAsync()
    $proc.StandardInput.NewLine="`n"
    $proc.StandardInput.AutoFlush=$true
    foreach($step in $Steps){
        $proc.StandardInput.WriteLine(($step|ConvertTo-Json -Compress))
        $line=$proc.StandardOutput.ReadLineAsync()
        if(!$line.Wait(15000)){throw 'No reply. Inspect foreground before retrying.'}
        if(!$line.Result){
            if($errorStream.Wait(2000)){throw "Control session closed. $($errorStream.Result)"}
            throw 'Unexpected end of control session'
        }
        $result=$line.Result|ConvertFrom-Json
        if($result.error){throw $result.error}
        $line.Result
        if($step.op -eq 'find' -and !$result.count){break}
    }
} finally {
    try {
        $proc.StandardInput.Close()
        if(!$proc.WaitForExit(2500)){$proc.Kill()}
    } finally {$proc.Dispose()}
}
}
