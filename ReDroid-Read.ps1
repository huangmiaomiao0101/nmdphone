# Read the current public results/detail page. No input, navigation or files.
param(
    [Parameter(Mandatory)][ValidateSet('heybox','xhs','douyin','pdd')][string]$App,
    [string]$Keyword='',
    [ValidateSet('Cards','Content','Specs')][string]$Mode='Cards',
    [ValidateRange(1,50)][int]$Top=6,
    [ValidateRange(0,4095)][int]$Offset=0,
    [switch]$Full
)
$ErrorActionPreference='Stop'
. "$PSScriptRoot\Config.ps1"
function Read-Page {
    $step=@{op='list';layout=$true;limit=800;offset=$Offset;maxChars=65536;waitMs=1800}
    & "$PSScriptRoot\MaoNodes.ps1" -App $App -Steps @($step) | ConvertFrom-Json
}
function Format-Label([string]$s){
    if(!$Full -and $s.Length -gt 90){
        $end=90
        if([char]::IsHighSurrogate($s[89])){$end--}
        return $s.Substring(0,$end)+"…[$($s.Length)]"
    }
    $s
}
Invoke-NmdLocked {
$page=Read-Page
$state='visibleOnly'
if($App -eq 'heybox' -and $Mode -eq 'Cards' -and !$Offset -and
   'et_search_edit' -in $page.nodes.id -and 'tv_name' -notin $page.nodes.id){
    Start-Sleep -Milliseconds 1800
    $page=Read-Page
    if('et_search_edit' -notin $page.nodes.id){$state='pageChanged'}
    elseif('tv_name' -notin $page.nodes.id){$state='unconfirmedEmpty'}
}
$labels=@(for($i=0;$i -lt $page.nodes.Count;$i++){
    $n=$page.nodes[$i]
    if($n.editable){continue}
    $values=@($n.text,$n.desc | Where-Object {$_} | Select-Object -Unique)
    $s=(($values -join ' ') -replace '[\u200B\uFEFF]','').Trim()
    if(!$s){continue}
    [pscustomobject]@{index=$i;group=$n.parent;id=$n.id;box=$n.bounds;label=$s}
})
$all=$labels.label -join ' '
$loginWindow=$false
if($App -in 'pdd','xhs'){
    $focus=& $adb -s $serial shell 'dumpsys window | grep mCurrentFocus=Window' | Select-Object -Last 1
    $prefix=if($App -eq 'xhs'){'com.xingin.xhs/'}else{'com.xunmeng.pinduoduo/'}
    if(!$focus -or !$focus.Contains($prefix)){$state='pageChanged'}
    $loginWindow=$focus -match '\.(DeviceOfflineRemindActivity|RegisterOrLoginActivityV2|LoginActivity)\b'
}
if($loginWindow -or $all -match '当前设备已退出登录|账号在其他设备|帐号在其他设备|请重新登录|请输入手机号|验证并登录|完成下列验证|安全验证|滑动拼图' -or
   ($all -match '重新登录|退出登录|登录即表示|登录后发现精彩内容|手机号登录' -and $all -notmatch '首页|推荐|搜索')){
    $state='checkAccess'
}
$items=@(foreach($v in $labels){
    if($state -in 'checkAccess','pageChanged'){break}
    $s=$v.label
    if($Keyword -and !$s.Contains($Keyword,[StringComparison]::OrdinalIgnoreCase)){continue}
    $row=[ordered]@{index=$v.index+$Offset;label=Format-Label $s}
    if($v.id){$row.id=$v.id}
    if($Mode -eq 'Content'){
        if(!$Full -and !$Keyword -and $s.Length -lt 10 -and $s -notmatch '评论|回复|展开|全文'){continue}
    }elseif($Mode -eq 'Specs'){
        if(!$Keyword -and !$page.nodes[$v.index].selected -and !$page.nodes[$v.index].checked -and
            $s -notmatch '价格|[¥￥]|元|券后|规格|已选|款式|套餐|容量|颜色|型号|拼单价|^\d+(\.\d+)?$'){continue}
        if($null -ne $v.group){$row.parent=$v.group+$Offset}
        if($page.nodes[$v.index].selected){$row.selected=$true}
        if($page.nodes[$v.index].checked){$row.checked=$true}
    }elseif($App -eq 'heybox'){
        if($v.id -notin 'tv_name','tv_appbar_title'){continue}
        if($null -ne $v.group){
            $group=@($labels|Where-Object group -eq $v.group)
            if(@($group|Where-Object id -eq 'tv_name').Count -eq 1){
                foreach($id in 'tv_current_price','tv_original_price'){
                    $price=@($group|Where-Object id -eq $id)
                    if($price.Count -eq 1){$row[$id]=Format-Label $price[0].label}
                }
            }
        }
    }elseif($App -eq 'douyin'){
        if(!$Keyword -and $s.Length -lt 12){continue}
        $row.bounds=$v.box
        $sales=@(foreach($a in $labels){
            $gap=$a.box[1]-$v.box[3]
            if($a.label -match '^已售' -and $a.box[0] -ge $v.box[0] -and $a.box[2] -le $v.box[2] -and
               $gap -ge 0 -and $gap -le 3*($v.box[3]-$v.box[1])){$a.label}
        })
        if($sales.Count -eq 1){$row.nearbySales=Format-Label $sales[0]}
    }else{
        if(!$Keyword -and $s.Length -lt 8){continue}
        if($App -eq 'pdd' -and $null -ne $v.group){
            $near=@($labels|Where-Object {$_.group -eq $v.group -and $_.index -ne $v.index -and
                $_.label -match '[¥￥]|元|券后|规格|已选|拼单价|^\d+(\.\d+)?$'}|Select-Object -First 5)
            if($near.Count){$row.sameParent=@($near|ForEach-Object {Format-Label $_.label})}
        }
    }
    $row
})
if(!$items.Count -and $state -eq 'visibleOnly'){$state='noVisibleMatch'}
$result=[ordered]@{state=$state;matches=$items.Count;items=@($items|Select-Object -First $Top)}
if($page.limited){$result.limitReason=$page.limitReason}
if(@($page.nodes|Where-Object {$_.textLength -or $_.descLength}).Count){$result.truncatedFields=$true}
$result|ConvertTo-Json -Depth 6 -Compress
}
