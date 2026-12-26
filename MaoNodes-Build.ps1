#requires -Version 7.0
param([switch]$Deploy)
$ErrorActionPreference='Stop'
. "$PSScriptRoot\Config.ps1"
$jdk=$nmd.Jdk ?? $env:JAVA_HOME
$java=Resolve-NmdTool $(if($jdk){"$jdk\bin\java.exe"}) 'java.exe'
$javac=Resolve-NmdTool $(if($jdk){"$jdk\bin\javac.exe"}) 'javac.exe'
$android=$nmd.AndroidJar ?? "$sdk\platforms\android-35\android.jar"
$d8=$nmd.D8Jar ?? "$sdk\build-tools\35.0.0\lib\d8.jar"
foreach($file in $android,$d8){if(!(Test-Path -LiteralPath $file -PathType Leaf)){throw "Missing SDK file: $file"}}
$b=Join-Path $PSScriptRoot 'build'
$null=New-Item -ItemType Directory -Force -Path $b
& $javac --release 11 -encoding UTF-8 -classpath $android -d $b "$PSScriptRoot\MaoNodes.java" "$PSScriptRoot\MaoNetCheck.java"
if($LASTEXITCODE){throw 'javac failed'}
& $java -cp $d8 com.android.tools.r8.D8 --min-api 34 --lib $android --output $b "$b\MaoNodes.class" "$b\MaoNetCheck.class"
if($LASTEXITCODE){throw 'D8 failed'}
if($Deploy){
    if((& $adb -s $serial shell getprop ro.boot.maord) -cne $expected){throw 'Unexpected device'}
    $path='/data/local/tmp/MaoNodes.dex'
    & $adb -s $serial push "$b\classes.dex" "$path.new"
    if($LASTEXITCODE){throw 'Push failed'}
    & $adb -s $serial shell "chmod 400 $path.new && mv $path.new $path"
    if($LASTEXITCODE -or ((& $adb -s $serial shell sha256sum $path) -split '\s+')[0] -ne (Get-FileHash "$b\classes.dex").Hash){throw 'Deploy failed'}
}
Get-FileHash "$b\classes.dex"
