# Android-only aggregation. No screenshots, key values, UI text, URLs or raw log lines.
[CmdletBinding()]
param([ValidateRange(1,120)][int]$Minutes=10,[switch]$Network)
$ErrorActionPreference='Stop'
. "$PSScriptRoot\Config.ps1"
Invoke-NmdLocked {
if((& $adb -s $serial shell getprop ro.boot.maord) -ne $expected){throw 'Wrong device or offline'}
$probe=@'
set -e
now=$(date +%s)
start=$((now - MINUTES_HERE * 60))
echo "Android $(date '+%F %T %z') zone=$(getprop persist.sys.timezone) language=$(getprop persist.sys.locale) default=$(getprop ro.product.locale)"
echo "auto_time=$(settings get global auto_time) auto_zone=$(settings get global auto_time_zone) sdk=$(getprop ro.build.version.sdk)"
echo "telephony_zone=$(cmd time_zone_detector is_telephony_detection_supported) location_zone=$(cmd time_zone_detector is_geo_detection_supported)"
dumpsys webviewupdate |grep 'Current WebView package' || :
dumpsys input |awk '/DispatchFrozen:/ && !found++ {print $1,$2}'
# Match only Android framework events and known error classes. Correlate by PID and time.
logcat -b events -b system -b main -b crash -d -v epoch |awk -v lo="$start" '
function app(s){
 if(index(s,"com.jingdong.app.mall"))return "JD"
 if(index(s,"com.taobao.taobao"))return "Taobao"
 return ""
}
function event(p,k){if(p!="") {counts[p" "k]++;latest[p" "k]=int($1)}}
$1~/^[0-9]+[.][0-9]+$/{
 tag=$5;sub(/:$/,"",tag)
 if(tag=="am_proc_start" || tag=="am_proc_died" || tag=="am_kill"){
   split($0,f,","); pid=f[2];name=(tag=="am_proc_start"?f[4]:f[3])
   if(tag=="am_proc_start"){
     owner[pid]=app(name)
     if($1>=lo && (name=="com.taobao.taobao" || name=="com.jingdong.app.mall"))event(owner[pid],"main_start")
   }
   if(tag=="am_proc_died")delete owner[pid]
 }
 if($1<lo)next
 if(!seen++)first=$1
 p=app($0)
 if(tag=="DEBUG" && /Cmdline: /)dumpOwner[$2]=p
 if(tag=="DEBUG" && /Abort message:/){
    if(/fdsan:/)event(dumpOwner[$2],"fd_ownership_abort")
    if(/Scudo ERROR: corrupted chunk header/)event(dumpOwner[$2],"heap_corruption_abort")
    if(/Cannot process signal 11/)event(dumpOwner[$2],"bridge_signal_abort")
 }
 if(tag=="am_kill" && /remove task/ && (name=="com.taobao.taobao" || name=="com.jingdong.app.mall"))event(p,"main_killed_on_task_removal")
 if(tag=="am_crash")event(p,/Native crash/?"native_crash":"app_crash")
 if(tag=="am_anr")event(p,/Input dispatching timed out/?"input_anr":"anr")
 if(tag=="wm_set_resumed_activity"){
    if(previous=="JD" && p=="Taobao" && /ContainerActivity/ && $1-resumedAt<5)
        event("Taobao","foreground_after_jd_within_5s")
    previous=p;resumedAt=$1
    event(p,"activity_resumed")
    if(/LoginActivity/)event(p,"login_activity")
    if(/ContainerActivity/)event(p,"container_activity")
 }
 if(tag=="InputDispatcher"){
    if(/dropping inconsistent event/)event(p,"inconsistent_input")
    if(/not responding|timed out/)event(p,"input_timeout")
 }
 if(tag=="ImeTracker" && /onShown|onRequestShow/)event(p,"ime_show_event")
 p=owner[$2]
 if(!p)next
 if(/SSLHandshakeException|ERR_CERT_|CertPathValidatorException/)event(p,"cert_error")
 if(/UnknownHostException|ERR_NAME_NOT_RESOLVED/)event(p,"dns_error")
 if(/SocketTimeoutException|ERR_CONNECTION_TIMED_OUT/)event(p,"timeout")
 if(/FATAL EXCEPTION|Fatal signal/)event(p,"fatal_log")
 if(/Fatal signal 11 .*DaemonThread-6/)event(p,"daemon_segv")
 if(/Fatal signal .*RenderThread/)event(p,"render_fatal")
 if(/UnsatisfiedLinkError.*EM_AARCH64.*EM_X86_64/)event(p,"abi_load_error")
 if(/WebViewFactory.*Loading com.android.webview/)event(p,"webview_load")
}
END{
 if(seen)printf "first_available_epoch=%.0f\n",first
 for(k in counts)print k"="counts[k]" last_epoch="latest[k]
}' |sort
for p in com.jingdong.app.mall com.taobao.taobao;do
 echo "$p"
 dumpsys package "$p"|awk '/versionName=|primaryCpuAbi=/{print $1}'
 ps -A -o PID,PPID,STAT,NAME |awk -v pkg="$p" '$4~/^zygote(64)?$/ {z[$1]=1} $4==pkg && z[$2] {print "main_pid=" $1 " state=" $3}'
 dumpsys activity exit-info "$p"|awk -v pkg="$p" '
 /timestamp=/{when=$1;sub(/^timestamp=/,"",when);when=when " " $2}
 $1=="process="pkg && !m++ {sub(/^.* reason=/,"");sub(/ subreason=.*/,"");print "last_main_exit",when,$0}
 $1~/^process=com[.]jingdong[.]app[.]mall:privileged_dong_process/ && /status=31$/ && !n++ {print "last_jd_child_signal31",when}'
 cmd appops get "$p"|awk -F: '/^[A-Z_]+:/ && $1~/^(READ_CLIPBOARD|READ_PHONE_STATE|GET_ACCOUNTS|READ_SMS|COARSE_LOCATION|FINE_LOCATION|CAMERA|RECORD_AUDIO|BLUETOOTH_SCAN|WIFI_SCAN)$/ {
 if(/time=/)print "recorded " $1
 if(/rejectTime=/)print "rejected " $1
 }'
done
'@
$probe=$probe.Replace('MINUTES_HERE',[string]$Minutes).Replace("`r",'')
& $adb -s $serial shell $probe | ForEach-Object {
    if($_ -match ' last_epoch=(\d+)$'){
        $stamp=[DateTimeOffset]::FromUnixTimeSeconds([long]$Matches[1]).ToLocalTime()
        $_ -replace ' last_epoch=\d+$',(" last="+$stamp.ToString('HH:mm:ss zzz'))
    }else{$_}
}
if($LASTEXITCODE){throw 'Android diagnostic failed'}
if($Network){
    & $adb -s $serial shell 'CLASSPATH=/data/local/tmp/MaoNodes.dex app_process / MaoNetCheck www.jd.com passport.jd.com www.taobao.com login.taobao.com' |
        ForEach-Object {
            if($_ -match '^([a-z.]+) \S+ (TLSv[0-9.]+ dns=\d+ tcp=\d+ tls=\d+)$'){"$($Matches[1]) $($Matches[2])"}
            elseif($_ -match '^([a-z.]+) ([A-Za-z]+Exception)'){"$($Matches[1]) $($Matches[2])"}
            else{'Unclassified network probe result'}
        }
}
}
