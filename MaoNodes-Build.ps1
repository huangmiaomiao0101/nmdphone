#requires -Version 7.0
param([switch]$Deploy)
$ErrorActionPreference='Stop'
. "$PSScriptRoot\ReDroid.ps1" -Deploy:$Deploy

Invoke-NmdLocked {
    $jdk=$nmd.Jdk ?? $env:JAVA_HOME
    $java=Resolve-NmdTool $(if($jdk){"$jdk\bin\java.exe"}) 'java.exe'
    $javac=Resolve-NmdTool $(if($jdk){"$jdk\bin\javac.exe"}) 'javac.exe'
    $android=$nmd.AndroidJar ?? "$sdk\platforms\android-35\android.jar"
    $d8=$nmd.D8Jar ?? "$sdk\build-tools\35.0.0\lib\d8.jar"
    foreach($file in $android,$d8){
        if(!(Test-Path -LiteralPath $file -PathType Leaf)){throw "Missing SDK file: $file"}
    }
    # Keep the last complete build if compilation or D8 fails.
    $stage=Join-Path $nmd.BuildDir ('.compile-'+[guid]::NewGuid().ToString('N'))
    $null=[IO.Directory]::CreateDirectory($stage)
    try {
        & $javac --release 11 -encoding UTF-8 -classpath $android -d $stage "$PSScriptRoot\MaoNodes.java" "$PSScriptRoot\MaoNetCheck.java"
        if($LASTEXITCODE){throw 'javac failed'}
        & $java -cp $d8 com.android.tools.r8.D8 --min-api 34 --lib $android --output $stage "$stage\MaoNodes.class" "$stage\MaoNetCheck.class"
        if($LASTEXITCODE){throw 'D8 failed'}
        [IO.File]::Move("$stage\classes.dex",$dexFile,$true)
    } finally {
        foreach($generated in 'MaoNodes.class','MaoNetCheck.class','classes.dex'){
            [IO.File]::Delete((Join-Path $stage $generated))
        }
        [IO.Directory]::Delete($stage)
    }
    if($Deploy){Invoke-NmdLifecycle Deploy -AllowDeploy}
    Get-FileHash -Algorithm SHA256 -LiteralPath $dexFile
}
