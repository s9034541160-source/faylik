param(
    [int]$Port = 8770,
    [switch]$NoOpen
)

$ErrorActionPreference = 'Stop'
try { [System.Net.ServicePointManager]::Expect100Continue = $false } catch { }
$BaseDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$StaticDir = Join-Path $BaseDir 'static'
$ApkPath = Join-Path $BaseDir 'faylik.apk'
if ($env:FAYLIK_PAIRS_FILE) { $PairsFile = $env:FAYLIK_PAIRS_FILE } else { $PairsFile = Join-Path $BaseDir 'faylik-pairs.json' }
$PairTtl = 900

$script:Token = ''
$script:ServerPort = $Port
$script:LanHosts = @()
$script:BaseUrls = @()
$script:App = @{ phone = $null; pair = $null; pairs = @() }
$script:Auto = $true
$script:Jobs = @{}
$script:Share = @{ enabled = $false; code = ''; token = ''; fails = @{} }
$script:Net = @{ pc = $null; saved = @() }
$WebHtmlPath = Join-Path $BaseDir 'android\app\assets\web.html'
try {
    Add-Type -AssemblyName System.IO.Compression -ErrorAction Stop
    Add-Type -AssemblyName System.IO.Compression.FileSystem -ErrorAction Stop
} catch { }

# --------------------------------------------------------------------------
# Общие помощники
# --------------------------------------------------------------------------

function New-RandomHex([int]$Bytes) {
    $buf = New-Object byte[] $Bytes
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($buf) } finally { $rng.Dispose() }
    return (-join ($buf | ForEach-Object { $_.ToString('x2') }))
}

function Get-UnixNow {
    return [double][DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
}

function Get-Prop($Obj, [string]$Name, $Default = $null) {
    if ($null -eq $Obj) { return $Default }
    if ($Obj -is [System.Collections.IDictionary]) {
        if ($Obj.Contains($Name)) {
            $v = $Obj[$Name]
            if ($null -ne $v) { return $v }
        }
        return $Default
    }
    $p = $Obj.PSObject.Properties[$Name]
    if ($null -eq $p -or $null -eq $p.Value) { return $Default }
    return $p.Value
}

function Remove-TrailingSlash([string]$Path) {
    return $Path.TrimEnd([char[]]@('\', '/'))
}

function Get-LanAddresses {
    $found = @()
    try {
        foreach ($ni in [System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
            if ($ni.OperationalStatus -ne [System.Net.NetworkInformation.OperationalStatus]::Up) { continue }
            if ($ni.NetworkInterfaceType -eq [System.Net.NetworkInformation.NetworkInterfaceType]::Loopback) { continue }
            foreach ($ua in $ni.GetIPProperties().UnicastAddresses) {
                $addr = $ua.Address
                if ($addr.AddressFamily -ne [System.Net.Sockets.AddressFamily]::InterNetwork) { continue }
                $ip = $addr.ToString()
                if ($ip.StartsWith('127.') -or $ip.StartsWith('169.254.') -or $ip.StartsWith('0.')) { continue }
                if ($found -notcontains $ip) { $found += $ip }
            }
        }
    } catch { }
    if ($found.Count -gt 1) {
        $found = @($found | Sort-Object @{ Expression = {
            if ($_.StartsWith('192.168.')) { 0 } elseif ($_.StartsWith('10.')) { 1 } elseif ($_.StartsWith('172.')) { 2 } else { 3 }
        } })
    }
    return ,$found
}

function Get-ErrorResponse($Err) {
    $ex = $Err.Exception
    while ($null -ne $ex) {
        if ($ex -is [System.Net.WebException] -and $null -ne $ex.Response) {
            return [System.Net.HttpWebResponse]$ex.Response
        }
        $ex = $ex.InnerException
    }
    return $null
}

function Copy-StreamBuffered($Src, $Dst) {
    $buf = New-Object byte[] (1024 * 1024)
    while (($n = $Src.Read($buf, 0, $buf.Length)) -gt 0) {
        $Dst.Write($buf, 0, $n)
    }
}

function Read-HeaderBlock($Stream) {
    $ms = New-Object System.IO.MemoryStream
    $state = 0
    while ($true) {
        $b = $Stream.ReadByte()
        if ($b -lt 0) { break }
        $ms.WriteByte([byte]$b)
        if ($b -eq 13) {
            if ($state -eq 2) { $state = 3 } else { $state = 1 }
        } elseif ($b -eq 10) {
            if ($state -eq 1) { $state = 2 } elseif ($state -eq 3) { break } else { $state = 0 }
        } else {
            $state = 0
        }
        if ($ms.Length -gt 131072) { break }
    }
    return [System.Text.Encoding]::UTF8.GetString($ms.ToArray())
}

function Send-Response($Stream, [int]$Code, [string]$Reason, [string]$ContentType, [byte[]]$Body, [hashtable]$Extra = @{}) {
    if ($null -eq $Body) { $Body = [byte[]]@() }
    $head = "HTTP/1.1 $Code $Reason`r`nContent-Type: $ContentType`r`nContent-Length: $($Body.Length)`r`nCache-Control: no-store`r`nX-Content-Type-Options: nosniff`r`nConnection: close`r`n"
    foreach ($k in $Extra.Keys) {
        $head += ($k + ': ' + $Extra[$k] + "`r`n")
    }
    $head += "`r`n"
    $hb = [System.Text.Encoding]::ASCII.GetBytes($head)
    $Stream.Write($hb, 0, $hb.Length)
    if ($Body.Length -gt 0) { $Stream.Write($Body, 0, $Body.Length) }
    $Stream.Flush()
}

function Send-Json($Stream, $Obj, [int]$Code = 200) {
    $json = ConvertTo-Json -InputObject $Obj -Depth 12 -Compress
    $reason = 'OK'
    if ($Code -eq 400) { $reason = 'Bad Request' }
    elseif ($Code -eq 403) { $reason = 'Forbidden' }
    elseif ($Code -eq 404) { $reason = 'Not Found' }
    elseif ($Code -eq 429) { $reason = 'Too Many Requests' }
    Send-Response $Stream $Code $reason 'application/json; charset=utf-8' ([System.Text.Encoding]::UTF8.GetBytes($json)) @{}
}

function Convert-BodyJson([string]$Text) {
    if (-not $Text -or -not $Text.Trim()) { return @{} }
    $obj = $Text | ConvertFrom-Json
    if ($null -eq $obj) { return @{} }
    if ($obj -isnot [System.Management.Automation.PSCustomObject]) { throw 'Некорректный запрос' }
    return $obj
}

# --------------------------------------------------------------------------
# Сохранённые пары и привязка телефона
# --------------------------------------------------------------------------

function Load-Pairs {
    try {
        if ([System.IO.File]::Exists($PairsFile)) {
            $text = [System.IO.File]::ReadAllText($PairsFile, [System.Text.Encoding]::UTF8)
            $doc = $text | ConvertFrom-Json
            $raw = @(Get-Prop $doc 'pairs' @())
            $list = @()
            foreach ($p in $raw) {
                $tok = [string](Get-Prop $p 'token' '')
                $url = [string](Get-Prop $p 'url' '')
                if (-not $tok -or -not $url) { continue }
                $last = 0.0
                try { $last = [double](Get-Prop $p 'last' 0) } catch { $last = 0.0 }
                $nm = [string](Get-Prop $p 'name' 'Телефон')
                if (-not $nm) { $nm = 'Телефон' }
                if ($nm.Length -gt 60) { $nm = $nm.Substring(0, 60) }
                $list += @{ token = $tok; name = $nm; url = $url; last = $last }
            }
            $list = @($list | Sort-Object { $_.last } -Descending)
            if ($list.Count -gt 10) { $list = @($list[0..9]) }
            return ,$list
        }
    } catch { }
    return ,@()
}

function Save-Pairs {
    try {
        $out = @()
        foreach ($p in @($script:App.pairs)) {
            $out += @{ token = $p.token; name = $p.name; url = $p.url; last = $p.last }
        }
        $outNet = @()
        foreach ($p in @($script:Net.saved)) {
            $outNet += @{ url = $p.url; name = $p.name; last = $p.last; token = [string](Get-Prop $p 'token' '') }
        }
        $doc = @{ pairs = $out; net_pcs = $outNet; share_token = [string]$script:Share.token }
        $json = ConvertTo-Json -InputObject $doc -Depth 6
        $tmp = $PairsFile + '.tmp'
        [System.IO.File]::WriteAllText($tmp, $json, (New-Object System.Text.UTF8Encoding($false)))
        if ([System.IO.File]::Exists($PairsFile)) { [System.IO.File]::Delete($PairsFile) }
        [System.IO.File]::Move($tmp, $PairsFile)
    } catch { }
}

function Load-NetSaved {
    $list = @()
    try {
        if ([System.IO.File]::Exists($PairsFile)) {
            $text = [System.IO.File]::ReadAllText($PairsFile, [System.Text.Encoding]::UTF8)
            $doc = $text | ConvertFrom-Json
            $raw = @(Get-Prop $doc 'net_pcs' @())
            foreach ($p in $raw) {
                $url = [string](Get-Prop $p 'url' '')
                if (-not $url) { continue }
                $nm = [string](Get-Prop $p 'name' '')
                if ($nm.Length -gt 60) { $nm = $nm.Substring(0, 60) }
                $last = 0.0
                try { $last = [double](Get-Prop $p 'last' 0) } catch { $last = 0.0 }
                $list += @{ url = $url; name = $nm; last = $last; token = [string](Get-Prop $p 'token' '') }
            }
            $list = @($list | Sort-Object { $_.last } -Descending)
            if ($list.Count -gt 10) { $list = @($list[0..9]) }
        }
    } catch { }
    return ,$list
}

function Load-ShareToken {
    try {
        if ([System.IO.File]::Exists($PairsFile)) {
            $text = [System.IO.File]::ReadAllText($PairsFile, [System.Text.Encoding]::UTF8)
            $doc = $text | ConvertFrom-Json
            $tok = [string](Get-Prop $doc 'share_token' '')
            if ($tok) { return $tok }
        }
    } catch { }
    return ''
}

function Get-PairId([string]$Token) {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try { $hash = $sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($Token)) } finally { $sha.Dispose() }
    return (-join ($hash[0..5] | ForEach-Object { $_.ToString('x2') }))
}

function Store-Pair($Phone) {
    $new = @()
    foreach ($p in @($script:App.pairs)) {
        if ($p.token -ne $Phone.token -and $p.url -ne $Phone.url) { $new += $p }
    }
    $entry = @{ token = $Phone.token; name = $Phone.name; url = $Phone.url; last = (Get-UnixNow) }
    $new = @($entry) + $new
    if ($new.Count -gt 10) { $new = @($new[0..9]) }
    $script:App.pairs = @($new)
    Save-Pairs
}

function Get-PairsPublic {
    $cur = $script:App.phone
    $out = @()
    foreach ($p in @($script:App.pairs)) {
        $hostName = $p.url
        try { $u = [Uri]$p.url; if ($u.Host) { $hostName = $u.Host } } catch { }
        $isCur = $false
        if ($null -ne $cur -and $cur.token -eq $p.token) { $isCur = $true }
        $out += @{
            id = (Get-PairId $p.token); name = $p.name; host = $hostName;
            url = $p.url; last = $p.last; current = $isCur
        }
    }
    return ,$out
}

function Get-AppStatus {
    $pairs = Get-PairsPublic
    $cur = $script:App.phone
    if ($null -eq $cur) {
        return @{ ok = $true; paired = $false; pairs = $pairs; connecting = $false; auto = [bool]$script:Auto }
    }
    $hostName = $cur.url
    try { $u = [Uri]$cur.url; if ($u.Host) { $hostName = $u.Host } } catch { }
    return @{ ok = $true; paired = $true; name = $cur.name; host = $hostName; pairs = $pairs; connecting = $false; auto = $true }
}

function Get-PcUrl {
    if ($script:BaseUrls.Count -gt 0) { return [string]$script:BaseUrls[0] }
    return ''
}

function Normalize-PhoneUrl([string]$Url) {
    $parts = $null
    try { $parts = [Uri]$Url } catch { throw 'Некорректный адрес телефона' }
    if (-not $parts -or $parts.Scheme -ne 'http' -or -not $parts.Host -or $parts.Port -le 0) { throw 'Некорректный адрес телефона' }
    return ('http://' + $parts.Host + ':' + $parts.Port)
}

function Make-PairCode {
    $code = New-RandomHex 3
    $script:App.pair = @{ code = $code; created = (Get-UnixNow) }
    $urls = @()
    foreach ($b in @($script:BaseUrls)) { $urls += ($b + '/pair/' + $code) }
    return @{ ok = $true; code = $code; urls = $urls; paired = ($null -ne $script:App.phone) }
}

function Register-Phone($Data) {
    $code = ([string](Get-Prop $Data 'code' '')).Trim()
    $url = ([string](Get-Prop $Data 'url' '')).Trim()
    $token = ([string](Get-Prop $Data 'token' '')).Trim()
    $name = ([string](Get-Prop $Data 'name' 'Телефон')).Trim()
    if (-not $name) { $name = 'Телефон' }
    if ($name.Length -gt 60) { $name = $name.Substring(0, 60) }
    if (-not $code -or -not $token -or $token.Length -gt 200) { throw 'Некорректные данные подключения' }
    $base = Normalize-PhoneUrl $url
    $pair = $script:App.pair
    if (-not $pair -or $pair.code -ne $code -or ((Get-UnixNow) - $pair.created) -gt $PairTtl) {
        throw 'QR-код устарел. Нажмите «Новый QR-код» на компьютере и отсканируйте его снова.'
    }
    $phone = @{ url = $base; token = $token; name = $name }
    $script:App.phone = $phone
    $script:App.pair = $null
    $script:Auto = $true
    Store-Pair $phone
    return @{ ok = $true; pc = (Get-PcUrl) }
}

function Register-Hello($Data) {
    $token = ([string](Get-Prop $Data 'token' '')).Trim()
    $url = ([string](Get-Prop $Data 'url' '')).Trim()
    $name = ([string](Get-Prop $Data 'name' 'Телефон')).Trim()
    if (-not $name) { $name = 'Телефон' }
    if ($name.Length -gt 60) { $name = $name.Substring(0, 60) }
    if (-not $token -or $token.Length -gt 200) { throw 'Некорректные данные подключения' }
    $base = Normalize-PhoneUrl $url
    $known = $false
    if ($null -ne $script:App.phone -and $script:App.phone.token -eq $token) {
        $script:App.phone.url = $base
        $script:App.phone.name = $name
        $known = $true
    }
    $found = $null
    foreach ($p in @($script:App.pairs)) {
        if ($p.token -eq $token) {
            $p.url = $base
            $p.name = $name
            $p.last = Get-UnixNow
            $found = $p
            $known = $true
        }
    }
    if (-not $known) { throw 'Телефон не привязан к этому компьютеру. Отсканируйте QR‑код на компьютере.' }
    if ($null -ne $found) {
        $script:App.pairs = @($script:App.pairs | Sort-Object { $_.last } -Descending)
        Save-Pairs
    }
    if ($null -ne $found -and $null -eq $script:App.phone -and $script:Auto) {
        try { [void](Connect-Saved '') } catch { }
    }
    return @{ ok = $true; pc = (Get-PcUrl) }
}

function Find-Pair([string]$PairId = '') {
    $pairs = @($script:App.pairs | Sort-Object { $_.last } -Descending)
    if ($PairId) {
        foreach ($p in $pairs) {
            if ((Get-PairId $p.token) -eq $PairId) { return $p }
        }
        throw 'Сохранённое подключение не найдено'
    }
    if ($pairs.Count -eq 0) { throw 'Нет сохранённых подключений' }
    return $pairs[0]
}

function Invoke-PhoneJson($Phone, [string]$Method, [string]$Endpoint, $Params = @{}, [int]$TimeoutSec = 30) {
    $qs = @()
    if ($null -ne $Params) {
        foreach ($k in @($Params.Keys)) {
            foreach ($v in @($Params[$k])) {
                $qs += ([Uri]::EscapeDataString([string]$k) + '=' + [Uri]::EscapeDataString([string]$v))
            }
        }
    }
    $qs += ('token=' + [Uri]::EscapeDataString([string]$Phone.token))
    $url = $Phone.url.TrimEnd('/') + $Endpoint + '?' + ($qs -join '&')
    $req = [System.Net.HttpWebRequest]::Create($url)
    $req.Method = $Method
    $req.Timeout = $TimeoutSec * 1000
    $req.ReadWriteTimeout = $TimeoutSec * 1000
    $req.Proxy = $null
    $resp = $null
    try {
        $resp = [System.Net.HttpWebResponse]$req.GetResponse()
    } catch {
        $resp = Get-ErrorResponse $_
    }
    if ($null -eq $resp) {
        throw 'Телефон не отвечает. Проверьте, что приложение faylik открыто и телефон в той же сети Wi‑Fi.'
    }
    $text = ''
    try {
        $reader = New-Object System.IO.StreamReader($resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
        $text = $reader.ReadToEnd()
        $reader.Close()
    } finally {
        try { $resp.Close() } catch { }
    }
    $obj = $null
    try { $obj = $text | ConvertFrom-Json } catch { }
    if ($null -eq $obj -or -not (Get-Prop $obj 'ok' $false)) {
        $err = 'Ошибка на телефоне'
        if ($null -ne $obj) {
            $e = [string](Get-Prop $obj 'error' '')
            if ($e) { $err = $e }
        }
        throw $err
    }
    return $obj
}

function Test-PairInfo($Pair, [int]$TimeoutSec = 4) {
    try {
        $info = Invoke-PhoneJson $Pair 'GET' '/api/info' @{} $TimeoutSec
    } catch {
        $m = $_.Exception.Message
        if ($m -eq 'Нет доступа') { throw 'сохранённое подключение устарело — отсканируйте новый QR‑код.' }
        if ($m -like 'Телефон не отвечает*') {
            throw 'телефон не отвечает. Убедитесь, что приложение faylik запущено и сервер в нём включён, а телефон в той же сети Wi‑Fi.'
        }
        throw
    }
    $nm = [string](Get-Prop $info 'name' $Pair.name)
    if (-not $nm) { $nm = [string]$Pair.name }
    $nm = $nm.Trim()
    if (-not $nm) { $nm = 'Телефон' }
    if ($nm.Length -gt 60) { $nm = $nm.Substring(0, 60) }
    return $nm
}

function Connect-Saved([string]$PairId = '') {
    $pair = Find-Pair $PairId
    $label = [string]$pair.name
    if (-not $label) { $label = 'Телефон' }
    try { $name = Test-PairInfo $pair 4 }
    catch { throw ('«' + $label + '»: ' + $_.Exception.Message) }
    $phone = @{ url = $pair.url; token = $pair.token; name = $name }
    $script:App.phone = $phone
    $script:App.pair = $null
    $script:Auto = $true
    Store-Pair $phone
    return Get-AppStatus
}

function Invoke-Forget([string]$PairId) {
    if (-not $PairId) { throw 'Не выбрано сохранённое подключение' }
    $new = @()
    $removed = $false
    foreach ($p in @($script:App.pairs)) {
        if ((Get-PairId $p.token) -eq $PairId) { $removed = $true } else { $new += $p }
    }
    if (-not $removed) { throw 'Сохранённое подключение не найдено' }
    $script:App.pairs = @($new)
    if ($null -ne $script:App.phone -and (Get-PairId $script:App.phone.token) -eq $PairId) {
        $script:App.phone = $null
        $script:App.pair = $null
    }
    Save-Pairs
    return Get-AppStatus
}

function Invoke-Autoconnect {
    if ($null -ne $script:App.phone) { return }
    if (-not $script:Auto) { return }
    if (@($script:App.pairs).Count -eq 0) { return }
    $pair = $script:App.pair
    if ($null -ne $pair -and ((Get-UnixNow) - $pair.created) -le $PairTtl) { return }
    try { [void](Connect-Saved '') } catch { }
}

function Get-AppPhone {
    if ($null -eq $script:App.phone) {
        throw 'Телефон не подключён. Откройте вкладку «Приложение» и отсканируйте QR‑код приложением faylik на телефоне.'
    }
    return $script:App.phone
}

function Get-AppRealDir([string]$Path) {
    $p = ([string]$Path).Trim()
    if (-not $p -or $p.StartsWith('@')) { throw 'Откройте папку внутри памяти телефона (например, «Внутренняя память»)' }
    return $p.TrimEnd('/')
}

function Invoke-AppList($Path, $Phone = $null) {
    if ($null -eq $Phone) { $Phone = Get-AppPhone }
    $phone = $Phone
    if (-not $Path) { $Path = '@root' }
    $data = Invoke-PhoneJson $phone 'GET' '/api/list' @{ path = $Path } 30
    $entries = @()
    foreach ($e in @(Get-Prop $data 'entries' @())) {
        $nm = [string](Get-Prop $e 'name' '')
        $pth = [string](Get-Prop $e 'path' '')
        if (-not $nm -or -not $pth) { continue }
        $entry = @{
            name = $nm; path = $pth; is_dir = [bool](Get-Prop $e 'is_dir' $false);
            size = [long](Get-Prop $e 'size' 0); mtime = [long](Get-Prop $e 'mtime' 0)
        }
        $et = Get-Prop $e 'total' $null
        $ef = Get-Prop $e 'free' $null
        if ($null -ne $et -and $null -ne $ef) {
            $entry.total = [long]$et
            $entry.free = [long]$ef
        }
        $entries += $entry
    }
    $entries = @($entries | Sort-Object @{ Expression = { if ($_.is_dir) { 0 } else { 1 } } }, @{ Expression = { $_.name.ToLowerInvariant() } })
    $rp = [string](Get-Prop $data 'path' $Path)
    $result = @{ ok = $true; path = $rp; entries = $entries }
    $dt = Get-Prop $data 'total' $null
    $df = Get-Prop $data 'free' $null
    if ($null -ne $dt -and $null -ne $df) {
        $result.total = [long]$dt
        $result.free = [long]$df
    }
    return $result
}

function Invoke-AppSize($Path, $Phone = $null) {
    if ($null -eq $Phone) { $Phone = Get-AppPhone }
    $phone = $Phone
    $target = Get-RemoteRealDir $phone ([string]$Path)
    $data = Invoke-PhoneJson $phone 'GET' '/api/size' @{ path = $target } 300
    return @{
        ok = $true
        size = [long](Get-Prop $data 'size' 0)
        files = [int](Get-Prop $data 'files' 0)
        dirs = [int](Get-Prop $data 'dirs' 0)
    }
}

function Invoke-AppMkdir($Path, $Name, $Phone = $null) {
    $nm = Validate-RemoteName $Name
    if ($null -eq $Phone) { $Phone = Get-AppPhone }
    $phone = $Phone
    $target = Get-RemoteRealDir $phone ([string]$Path)
    $data = Invoke-PhoneJson $phone 'POST' '/api/mkdir' @{ path = $target; name = $nm } 30
    return @{ ok = $true; path = [string](Get-Prop $data 'path' '') }
}

function Invoke-AppRename($Path, $NewName, $Phone = $null) {
    $nm = Validate-RemoteName $NewName
    if ($null -eq $Phone) { $Phone = Get-AppPhone }
    $phone = $Phone
    $target = Get-RemoteRealDir $phone ([string]$Path)
    [void](Invoke-PhoneJson $phone 'POST' '/api/rename' @{ path = $target; new_name = $nm } 30)
    return @{ ok = $true }
}

function Invoke-AppDelete([string]$DirPath, $Names, $Phone = $null) {
    $arr = @($Names)
    if ($arr.Count -eq 0) { throw 'Ничего не выбрано' }
    if ($null -eq $Phone) { $Phone = Get-AppPhone }
    $phone = $Phone
    $base = Get-RemoteRealDir $phone $DirPath
    $paths = @()
    foreach ($n in $arr) {
        $nm = Validate-RemoteName $n
        $paths += (Join-RemotePath $phone $base $nm)
    }
    [void](Invoke-PhoneJson $phone 'POST' '/api/delete' @{ path = $paths } 120)
    return @{ ok = $true }
}

function Get-NormConflict($Value) {
    $v = ([string]$Value).Trim().ToLowerInvariant()
    if ($v -eq 'ask' -or $v -eq 'replace' -or $v -eq 'copy' -or $v -eq 'skip') { return $v }
    return 'copy'
}

function Test-SamePath([string]$A, [string]$B) {
    try {
        $na = (Remove-TrailingSlash ([System.IO.Path]::GetFullPath($A))).ToLowerInvariant()
        $nb = (Remove-TrailingSlash ([System.IO.Path]::GetFullPath($B))).ToLowerInvariant()
        return ($na -eq $nb)
    } catch { return $false }
}

function Split-PhonePath([string]$Path) {
    $clean = ([string]$Path).Trim().TrimEnd([char[]]@('/', '\'))
    $idx = $clean.LastIndexOfAny([char[]]@('/', '\'))
    if ($idx -lt 0) { return @{ parent = ''; base = $clean } }
    $parent = $clean.Substring(0, $idx)
    if (-not $parent -and $clean.StartsWith('/')) { $parent = '/' }
    if ($parent -match '^[A-Za-z]:$') { $parent += '\' }
    return @{ parent = $parent; base = $clean.Substring($idx + 1) }
}

function Invoke-AppPaste($Data, $Phone = $null) {
    $op = [string](Get-Prop $Data 'op' '')
    if ($op -ne 'copy' -and $op -ne 'move') { throw 'Неизвестная операция' }
    if ($null -eq $Phone) { $Phone = Get-AppPhone }
    $phone = $Phone
    $dest = Get-RemoteRealDir $phone ([string](Get-Prop $Data 'dest' ''))
    $items = @(Get-Prop $Data 'items' @())
    if ($items.Count -eq 0) { throw 'Ничего не выбрано' }
    $mode = Get-NormConflict (Get-Prop $Data 'on_conflict' '')
    $paths = @()
    foreach ($raw in $items) {
        $p = [string]$raw
        if (-not $p -or $p.StartsWith('@')) { throw ('Некорректный путь ' + (Get-DevicePlace $phone)) }
        $paths += $p
    }
    $existing = @{}
    try {
        foreach ($e in (Get-PhoneEntries $phone $dest)) {
            $en = [string](Get-Prop $e 'name' '')
            if ($en) { $existing[$en] = [bool](Get-Prop $e 'is_dir' $false) }
        }
    } catch { $existing = @{} }
    $conflicts = @()
    foreach ($p in $paths) {
        $sp = Split-PhonePath $p
        if (-not $sp.base) { continue }
        if ($sp.parent -eq $dest) { continue }
        if ($existing.ContainsKey($sp.base) -and ($conflicts -notcontains $sp.base)) { $conflicts += $sp.base }
    }
    $skipped = 0
    if ($mode -eq 'ask' -and $conflicts.Count -gt 0) {
        return @{ ok = $true; need_conflict = $true; conflicts = @($conflicts) }
    }
    if ($conflicts.Count -gt 0 -and $mode -eq 'skip') {
        $kept = @()
        foreach ($p in $paths) {
            $sp = Split-PhonePath $p
            if ($sp.parent -ne $dest -and $existing.ContainsKey($sp.base)) { $skipped++; continue }
            $kept += $p
        }
        $paths = $kept
    } elseif ($conflicts.Count -gt 0 -and $mode -eq 'replace') {
        foreach ($p in $paths) {
            $sp = Split-PhonePath $p
            if (-not $existing.ContainsKey($sp.base) -or -not $existing[$sp.base]) { continue }
            $srcIsDir = $true
            try {
                foreach ($e in (Get-PhoneEntries $phone $sp.parent)) {
                    if ([string](Get-Prop $e 'name' '') -eq $sp.base) { $srcIsDir = [bool](Get-Prop $e 'is_dir' $false); break }
                }
            } catch { }
            if (-not $srcIsDir) {
                throw ('Не удалось заменить «' + $sp.base + '»: ' + (Get-DevicePlace $phone) + ' уже есть папка с таким именем')
            }
        }
        $delPaths = @()
        foreach ($n in $conflicts) { $delPaths += (Join-RemotePath $phone $dest ([string]$n)) }
        if ($delPaths.Count -gt 0) {
            [void](Invoke-PhoneJson $phone 'POST' '/api/delete' @{ path = $delPaths } 120)
        }
    }
    $processed = 0
    if ($paths.Count -gt 0) {
        $res = Invoke-PhoneJson $phone 'POST' ('/api/' + $op) @{ dest_dir = $dest; path = $paths } 300
        $processed = [int](Get-Prop $res 'processed' 0)
    }
    $result = @{ ok = $true; processed = $processed }
    if ($skipped -gt 0) { $result.skipped = $skipped }
    return $result
}

function Invoke-PhoneList([string]$Backend, [string]$Path) {
    if ($Backend -eq 'ftp') { throw 'FTP в PowerShell‑версии недоступен — используйте вкладку «Приложение».' }
    if ($Backend -eq 'mtp') { throw 'USB (MTP) в PowerShell‑версии недоступен — используйте вкладку «Приложение».' }
    if ($Backend -eq 'app') { return Invoke-AppList $Path }
    if ($Backend -eq 'net') { return Invoke-AppList $Path (Get-NetPhone) }
    throw 'Неизвестный способ подключения'
}

function Invoke-PhoneSize([string]$Backend, [string]$Path) {
    if ($Backend -eq 'ftp') { throw 'FTP в PowerShell‑версии недоступен — используйте вкладку «Приложение».' }
    if ($Backend -eq 'mtp') { throw 'USB (MTP) в PowerShell‑версии недоступен — используйте вкладку «Приложение».' }
    if ($Backend -eq 'app') { return Invoke-AppSize $Path }
    if ($Backend -eq 'net') { return Invoke-AppSize $Path (Get-NetPhone) }
    throw 'Неизвестный способ подключения'
}

function Invoke-PhoneMkdir([string]$Backend, [string]$Path, $Name) {
    if ($Backend -eq 'ftp') { throw 'FTP в PowerShell‑версии недоступен — используйте вкладку «Приложение».' }
    if ($Backend -eq 'mtp') { throw 'USB (MTP) в PowerShell‑версии недоступен — используйте вкладку «Приложение».' }
    if ($Backend -eq 'app') { return Invoke-AppMkdir $Path $Name }
    if ($Backend -eq 'net') { return Invoke-AppMkdir $Path $Name (Get-NetPhone) }
    throw 'Неизвестный способ подключения'
}

function Invoke-PhoneRename([string]$Backend, [string]$Path, $NewName) {
    if ($Backend -eq 'ftp') { throw 'FTP в PowerShell‑версии недоступен — используйте вкладку «Приложение».' }
    if ($Backend -eq 'mtp') { throw 'USB (MTP) в PowerShell‑версии недоступен — используйте вкладку «Приложение».' }
    if ($Backend -eq 'app') { return Invoke-AppRename $Path $NewName }
    if ($Backend -eq 'net') { return Invoke-AppRename $Path $NewName (Get-NetPhone) }
    throw 'Неизвестный способ подключения'
}

function Invoke-PhoneDelete([string]$Backend, [string]$Path, $Names) {
    if ($Backend -eq 'ftp') { throw 'FTP в PowerShell‑версии недоступен — используйте вкладку «Приложение».' }
    if ($Backend -eq 'mtp') { throw 'USB (MTP) в PowerShell‑версии недоступен — используйте вкладку «Приложение».' }
    if ($Backend -eq 'app') { return Invoke-AppDelete $Path $Names }
    if ($Backend -eq 'net') { return Invoke-AppDelete $Path $Names (Get-NetPhone) }
    throw 'Неизвестный способ подключения'
}

# --------------------------------------------------------------------------
# Имена, локальная файловая система
# --------------------------------------------------------------------------

function Validate-LocalName($Name) {
    $s = ([string]$Name).Trim()
    if (-not $s) { throw 'Введите имя' }
    if ($s -eq '.' -or $s -eq '..') { throw 'Недопустимое имя' }
    if ($s -match '[\\/:*?"<>|\x00-\x1f]') { throw 'Недопустимое имя: нельзя использовать \ / : * ? " < > |' }
    if ($s.EndsWith('.')) { throw 'Имя не может заканчиваться точкой' }
    return $s
}

function Validate-RemoteName($Name) {
    $s = ([string]$Name).Trim()
    if (-not $s -or $s -eq '.' -or $s -eq '..' -or $s.Contains('/') -or $s.Contains('\') -or ($s -match '[\x00-\x1f]')) {
        throw 'Недопустимое имя для телефона'
    }
    return $s
}

function Get-LocalCrumbs([string]$Full) {
    $parts = @()
    $cur = $Full
    while ($true) {
        $di = New-Object System.IO.DirectoryInfo($cur)
        $nm = $di.Name
        if (-not $nm) { $nm = $cur.TrimEnd([char[]]@('\')) }
        $parts = @(@{ name = $nm; path = $cur }) + $parts
        $parent = $di.Parent
        if ($null -eq $parent) { break }
        $cur = $parent.FullName
    }
    $all = @(@{ name = 'Главная'; path = '@home' }, @{ name = 'Этот компьютер'; path = '@drives' }) + $parts
    return ,$all
}

function Get-LocalList($Path) {
    $path = [string]$Path
    if (-not $path -or $path -eq '@home') {
        $entries = @()
        $entries += @{ name = 'Этот компьютер'; path = '@drives'; is_dir = $true; size = 0; mtime = 0 }
        $userHome = [Environment]::GetFolderPath('UserProfile')
        $entries += @{ name = 'Домашняя папка'; path = $userHome; is_dir = $true; size = 0; mtime = 0 }
        $folders = @(
            @{ label = 'Рабочий стол'; path = [Environment]::GetFolderPath('Desktop') },
            @{ label = 'Загрузки'; path = (Join-Path $userHome 'Downloads') },
            @{ label = 'Документы'; path = [Environment]::GetFolderPath('MyDocuments') },
            @{ label = 'Изображения'; path = [Environment]::GetFolderPath('MyPictures') },
            @{ label = 'Видео'; path = [Environment]::GetFolderPath('MyVideos') }
        )
        foreach ($f in $folders) {
            if ($f.path -and [System.IO.Directory]::Exists($f.path)) {
                $entries += @{ name = $f.label; path = $f.path; is_dir = $true; size = 0; mtime = 0 }
            }
        }
        $crumbs = @(@{ name = 'Главная'; path = '@home' })
        return @{ ok = $true; path = '@home'; parent = $null; writable = $false; crumbs = $crumbs; entries = $entries }
    }
    if ($path -eq '@drives') {
        $entries = @()
        foreach ($d in [System.IO.DriveInfo]::GetDrives()) {
            $root = $d.Name
            $letter = $root.TrimEnd([char[]]@('\'))
            $label = 'Диск ' + $letter
            try {
                if ($d.VolumeLabel) { $label = $d.VolumeLabel + ' (' + $letter + ')' }
            } catch { }
            $e = @{ name = $label; path = $root; is_dir = $true; size = 0; mtime = 0 }
            try {
                $e.total = [long]$d.TotalSize
                $e.free = [long]$d.AvailableFreeSpace
            } catch { }
            $entries += $e
        }
        $crumbs = @(@{ name = 'Главная'; path = '@home' }, @{ name = 'Этот компьютер'; path = '@drives' })
        return @{ ok = $true; path = '@drives'; parent = '@home'; writable = $false; crumbs = $crumbs; entries = $entries }
    }
    if (-not [System.IO.Path]::IsPathRooted($path)) { throw 'Некорректный путь' }
    $full = [System.IO.Path]::GetFullPath($path)
    if (-not [System.IO.Directory]::Exists($full)) {
        if ([System.IO.File]::Exists($full)) { throw 'Это не папка' }
        throw 'Папка не найдена'
    }
    $entries = @()
    try {
        foreach ($item in [System.IO.Directory]::EnumerateFileSystemEntries($full)) {
            try {
                $attr = [System.IO.File]::GetAttributes($item)
                $isDir = (($attr -band [System.IO.FileAttributes]::Directory) -ne 0)
                $size = [long]0
                $mtime = [long]0
                if ($isDir) {
                    $dto = New-Object System.DateTimeOffset([System.IO.Directory]::GetLastWriteTimeUtc($item))
                    $mtime = [long]$dto.ToUnixTimeSeconds()
                } else {
                    $fi = New-Object System.IO.FileInfo($item)
                    $size = [long]$fi.Length
                    $dto = New-Object System.DateTimeOffset($fi.LastWriteTimeUtc)
                    $mtime = [long]$dto.ToUnixTimeSeconds()
                }
                $nm = [System.IO.Path]::GetFileName($item)
                $entries += @{ name = $nm; path = $item; is_dir = $isDir; size = $size; mtime = $mtime }
            } catch { continue }
        }
    } catch {
        throw ('Не удалось прочитать папку: ' + $_.Exception.Message)
    }
    $entries = @($entries | Sort-Object @{ Expression = { if ($_.is_dir) { 0 } else { 1 } } }, @{ Expression = { $_.name.ToLowerInvariant() } })
    $parent = [System.IO.Directory]::GetParent($full)
    $parentPath = '@drives'
    if ($null -ne $parent) { $parentPath = $parent.FullName }
    $crumbs = Get-LocalCrumbs $full
    return @{ ok = $true; path = $full; parent = $parentPath; writable = $true; crumbs = $crumbs; entries = $entries }
}

function Invoke-LocalMkdir($Data) {
    $path = [string](Get-Prop $Data 'path' '')
    if (-not [System.IO.Path]::IsPathRooted($path) -or -not [System.IO.Directory]::Exists($path)) { throw 'Папка недоступна' }
    $base = [System.IO.Path]::GetFullPath($path)
    $name = Validate-LocalName (Get-Prop $Data 'name' '')
    $target = [System.IO.Path]::Combine($base, $name)
    if ([System.IO.Directory]::Exists($target) -or [System.IO.File]::Exists($target)) { throw 'Уже существует' }
    try { [void][System.IO.Directory]::CreateDirectory($target) } catch { throw ('Не удалось создать папку: ' + $_.Exception.Message) }
    return @{ ok = $true; path = $target }
}

function Invoke-LocalRename($Data) {
    $path = [string](Get-Prop $Data 'path' '')
    if (-not [System.IO.Path]::IsPathRooted($path)) { throw 'Некорректный путь' }
    $full = [System.IO.Path]::GetFullPath($path)
    $isDir = [System.IO.Directory]::Exists($full)
    if (-not $isDir -and -not [System.IO.File]::Exists($full)) { throw 'Не найдено' }
    $parent = [System.IO.Path]::GetDirectoryName($full)
    if (-not $parent) { throw 'Нельзя переименовать корень диска' }
    $newName = Validate-LocalName (Get-Prop $Data 'new_name' '')
    $target = [System.IO.Path]::Combine($parent, $newName)
    if ($target -ieq $full) { return @{ ok = $true; path = $full } }
    if ([System.IO.Directory]::Exists($target) -or [System.IO.File]::Exists($target)) { throw 'Уже существует' }
    try {
        if ($isDir) { [System.IO.Directory]::Move($full, $target) } else { [System.IO.File]::Move($full, $target) }
    } catch { throw ('Не удалось переименовать: ' + $_.Exception.Message) }
    return @{ ok = $true; path = $target }
}

function Remove-ToRecycleBin([string[]]$Paths) {
    Add-Type -AssemblyName Microsoft.VisualBasic
    foreach ($p in $Paths) {
        if ([System.IO.Directory]::Exists($p)) {
            [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory($p,
                [Microsoft.VisualBasic.FileIO.UIOption]::OnlyErrorDialogs,
                [Microsoft.VisualBasic.FileIO.RecycleOption]::SendToRecycleBin)
        } elseif ([System.IO.File]::Exists($p)) {
            [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile($p,
                [Microsoft.VisualBasic.FileIO.UIOption]::OnlyErrorDialogs,
                [Microsoft.VisualBasic.FileIO.RecycleOption]::SendToRecycleBin)
        }
    }
}

function Invoke-LocalDelete($Data) {
    $paths = @(Get-Prop $Data 'paths' @())
    if ($paths.Count -eq 0) { throw 'Ничего не выбрано' }
    $targets = @()
    foreach ($raw in $paths) {
        $p = [string]$raw
        if (-not [System.IO.Path]::IsPathRooted($p)) { throw 'Некорректный путь' }
        $full = [System.IO.Path]::GetFullPath($p)
        if (-not [System.IO.Path]::GetDirectoryName($full)) { throw 'Нельзя удалить корень диска' }
        if ([System.IO.Directory]::Exists($full) -or [System.IO.File]::Exists($full)) { $targets += $full }
    }
    if ($targets.Count -eq 0) { return @{ ok = $true; deleted = 0; recycled = $true } }
    try { Remove-ToRecycleBin $targets } catch { throw ('Не удалось удалить: ' + $_.Exception.Message) }
    return @{ ok = $true; deleted = $targets.Count; recycled = $true }
}

function Invoke-LocalOpen($Data) {
    $p = [string](Get-Prop $Data 'path' '')
    if (-not [System.IO.Path]::IsPathRooted($p)) { throw 'Некорректный путь' }
    $full = [System.IO.Path]::GetFullPath($p)
    if (-not [System.IO.File]::Exists($full) -and -not [System.IO.Directory]::Exists($full)) { throw 'Не найдено' }
    if (-not [System.IO.Path]::GetDirectoryName($full)) { throw 'Некорректный путь' }
    try { Start-Process -FilePath $full } catch { throw ('Не удалось открыть: ' + $_.Exception.Message) }
    return @{ ok = $true }
}

function Invoke-LocalReveal($Data) {
    $p = [string](Get-Prop $Data 'path' '')
    if (-not [System.IO.Path]::IsPathRooted($p)) { throw 'Некорректный путь' }
    $full = [System.IO.Path]::GetFullPath($p)
    if (-not [System.IO.File]::Exists($full) -and -not [System.IO.Directory]::Exists($full)) { throw 'Не найдено' }
    if (-not [System.IO.Path]::GetDirectoryName($full)) { throw 'Корень диска открывается в Проводнике отдельной кнопкой' }
    try { Start-Process -FilePath 'explorer.exe' -ArgumentList ('/select,"' + $full + '"') } catch { throw ('Не удалось показать в проводнике: ' + $_.Exception.Message) }
    return @{ ok = $true }
}

function Get-UniqueLocalName([string]$Dir, [string]$Name) {
    $cand = [System.IO.Path]::Combine($Dir, $Name)
    if (-not [System.IO.Directory]::Exists($cand) -and -not [System.IO.File]::Exists($cand)) { return $Name }
    $stem = $Name
    $ext = ''
    $idx = $Name.LastIndexOf('.')
    if ($idx -gt 0) {
        $stem = $Name.Substring(0, $idx)
        $ext = $Name.Substring($idx)
    }
    for ($i = 1; $i -lt 1000; $i++) {
        if ($ext) { $n = "$stem ($i)$ext" } else { $n = "$stem ($i)" }
        $cand = [System.IO.Path]::Combine($Dir, $n)
        if (-not [System.IO.Directory]::Exists($cand) -and -not [System.IO.File]::Exists($cand)) { return $n }
    }
    $suffix = New-RandomHex 3
    if ($ext) { return "$stem ($suffix)$ext" }
    return "$stem ($suffix)"
}

function Copy-LocalPath([string]$Src, [string]$Dst) {
    if ([System.IO.Directory]::Exists($Src)) {
        [void][System.IO.Directory]::CreateDirectory($Dst)
        foreach ($entry in [System.IO.Directory]::EnumerateFileSystemEntries($Src)) {
            $nm = [System.IO.Path]::GetFileName($entry)
            Copy-LocalPath $entry ([System.IO.Path]::Combine($Dst, $nm))
        }
    } else {
        $parent = [System.IO.Path]::GetDirectoryName($Dst)
        if ($parent) { [void][System.IO.Directory]::CreateDirectory($parent) }
        [System.IO.File]::Copy($Src, $Dst, $false)
    }
}

function New-Job([string]$Kind, [int]$Total) {
    $id = New-RandomHex 6
    $job = @{
        id = $id; kind = $Kind; state = 'running'; total = $Total; done = 0; current = '';
        bytes_done = [long]0; bytes_total = [long]0; error = '';
        created = (Get-UnixNow); finished = [double]0
    }
    $script:Jobs[$id] = $job
    return $job
}

function Set-JobError($Job, [string]$Message) {
    $Job.state = 'error'
    $Job.error = $Message
    $Job.finished = Get-UnixNow
}

function Set-JobDone($Job) {
    $Job.state = 'done'
    $Job.finished = Get-UnixNow
}

function Invoke-LocalTransfer($Data) {
    $op = [string](Get-Prop $Data 'op' '')
    if ($op -ne 'copy' -and $op -ne 'move') { throw 'Неизвестная операция' }
    $dest = [string](Get-Prop $Data 'dest' '')
    if (-not [System.IO.Path]::IsPathRooted($dest) -or -not [System.IO.Directory]::Exists($dest)) {
        throw 'Сначала откройте папку на компьютере, куда вставить'
    }
    $destFull = [System.IO.Path]::GetFullPath($dest)
    $items = @(Get-Prop $Data 'items' @())
    if ($items.Count -eq 0) { throw 'Ничего не выбрано' }
    $mode = Get-NormConflict (Get-Prop $Data 'on_conflict' '')
    $entries = @()
    $conflicts = @()
    foreach ($raw in $items) {
        $p = [string]$raw
        if ($raw -is [System.Management.Automation.PSCustomObject]) { $p = [string](Get-Prop $raw 'path' '') }
        if (-not [System.IO.Path]::IsPathRooted($p)) { throw 'Некорректный путь' }
        $full = [System.IO.Path]::GetFullPath($p)
        $isDir = [System.IO.Directory]::Exists($full)
        if (-not $isDir -and -not [System.IO.File]::Exists($full)) { throw 'Файл не найден на компьютере' }
        if (-not [System.IO.Path]::GetDirectoryName($full)) { throw 'Нельзя перенести корень диска' }
        $name = [System.IO.Path]::GetFileName($full)
        $target = [System.IO.Path]::Combine($destFull, $name)
        $exists = [System.IO.Directory]::Exists($target) -or [System.IO.File]::Exists($target)
        $conflict = $exists -and (-not (Test-SamePath $full $target))
        $entries += @{ path = $full; name = $name; isDir = $isDir; conflict = [bool]$conflict }
        if ($conflict -and ($conflicts -notcontains $name)) { $conflicts += $name }
    }
    if ($mode -eq 'ask' -and $conflicts.Count -gt 0) {
        return @{ ok = $true; need_conflict = $true; conflicts = @($conflicts) }
    }
    $skipped = 0
    $paths = @()
    if ($conflicts.Count -gt 0 -and $mode -eq 'skip') {
        foreach ($e in $entries) {
            if ($e.conflict) { $skipped++; continue }
            $paths += [string]$e.path
        }
        if ($paths.Count -eq 0) {
            return @{ ok = $true; skipped = $skipped }
        }
    } else {
        foreach ($e in $entries) { $paths += [string]$e.path }
    }
    if ($conflicts.Count -gt 0 -and $mode -eq 'replace') {
        $targets = @()
        foreach ($n in $conflicts) {
            $t = [System.IO.Path]::Combine($destFull, [string]$n)
            if (-not ([System.IO.Directory]::Exists($t) -or [System.IO.File]::Exists($t))) { continue }
            if ([System.IO.Directory]::Exists($t)) {
                foreach ($e in $entries) {
                    if ($e.conflict -and $e.name -eq $n -and -not $e.isDir) {
                        throw ('Не удалось заменить «' + $n + '»: на компьютере уже есть папка с таким именем')
                    }
                }
            }
            $targets += $t
        }
        if ($targets.Count -gt 0) {
            [void](Invoke-LocalDelete @{ paths = $targets })
        }
    }
    $job = New-Job ('local_' + $op) $paths.Count
    try {
        foreach ($src in $paths) {
            $isDir = [System.IO.Directory]::Exists($src)
            $name = [System.IO.Path]::GetFileName($src)
            if (-not $name) { throw 'Некорректный путь' }
            $parent = Remove-TrailingSlash ([System.IO.Path]::GetDirectoryName($src))
            if ($parent -ieq (Remove-TrailingSlash $destFull)) { $job.done++; continue }
            if ($isDir) {
                $srcNorm = Remove-TrailingSlash $src
                $destNorm = Remove-TrailingSlash $destFull
                if ($destNorm -ieq $srcNorm -or $destNorm.StartsWith($srcNorm + '\', [System.StringComparison]::OrdinalIgnoreCase)) {
                    if ($op -eq 'move') { throw ('Нельзя переместить папку «' + $name + '» внутрь себя') }
                    throw ('Нельзя скопировать папку «' + $name + '» внутрь себя')
                }
            }
            $targetName = Get-UniqueLocalName $destFull $name
            $target = [System.IO.Path]::Combine($destFull, $targetName)
            $job.current = $name
            if ($op -eq 'move') {
                try {
                    if ($isDir) { [System.IO.Directory]::Move($src, $target) } else { [System.IO.File]::Move($src, $target) }
                } catch { throw ('Не удалось переместить «' + $name + '»: ' + $_.Exception.Message) }
            } else {
                try { Copy-LocalPath $src $target } catch { throw ('Не удалось скопировать «' + $name + '»: ' + $_.Exception.Message) }
            }
            $job.done++
        }
        Set-JobDone $job
    } catch {
        Set-JobError $job $_.Exception.Message
    }
    $result = @{ ok = $true; job = $job.id }
    if ($skipped -gt 0) { $result.skipped = $skipped }
    return $result
}

# --------------------------------------------------------------------------
# Передача файлов между компьютером и телефоном (через приложение)
# --------------------------------------------------------------------------

function Expand-LocalItems([string[]]$Paths) {
    $out = @()
    foreach ($p in $Paths) {
        $full = [System.IO.Path]::GetFullPath($p)
        if ([System.IO.Directory]::Exists($full)) {
            $baseName = [System.IO.Path]::GetFileName((Remove-TrailingSlash $full))
            $baseLen = (Remove-TrailingSlash $full).Length
            $files = [System.IO.Directory]::GetFiles($full, '*', [System.IO.SearchOption]::AllDirectories)
            [Array]::Sort($files, [System.StringComparer]::Ordinal)
            foreach ($f in $files) {
                $relPath = $f.Substring($baseLen).TrimStart('\')
                $parts = @($baseName) + @($relPath.Split('\'))
                $out += @{ file = $f; rel = $parts }
            }
        } elseif ([System.IO.File]::Exists($full)) {
            $out += @{ file = $full; rel = @([System.IO.Path]::GetFileName($full)) }
        } else {
            throw ('Не найдено: ' + [System.IO.Path]::GetFileName($full))
        }
    }
    return ,$out
}

function Send-FileToPhone($Phone, [string]$LocalPath, [string]$RemoteDir, [string]$Name, [long]$Size, $Job) {
    $url = $Phone.url.TrimEnd('/') + '/api/upload?token=' + [Uri]::EscapeDataString([string]$Phone.token) +
        '&path=' + [Uri]::EscapeDataString($RemoteDir) +
        '&name=' + [Uri]::EscapeDataString($Name)
    $req = [System.Net.HttpWebRequest]::Create($url)
    $req.Method = 'POST'
    $req.Timeout = 300000
    $req.ReadWriteTimeout = 300000
    $req.Proxy = $null
    $req.ContentType = 'application/octet-stream'
    $req.ContentLength = $Size
    $req.AllowWriteStreamBuffering = $false
    $resp = $null
    try {
        $rstream = $req.GetRequestStream()
        $fstream = [System.IO.File]::OpenRead($LocalPath)
        try { Copy-StreamBuffered $fstream $rstream } finally { $fstream.Close() }
        $rstream.Close()
    } catch {
        throw ('Не удалось отправить «' + $Name + '»: ' + $_.Exception.Message)
    }
    try {
        $resp = [System.Net.HttpWebResponse]$req.GetResponse()
    } catch {
        $resp = Get-ErrorResponse $_
    }
    if ($null -eq $resp) { throw ('Не удалось отправить «' + $Name + '»: нет ответа от телефона') }
    $txt = ''
    try {
        $reader = New-Object System.IO.StreamReader($resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
        $txt = $reader.ReadToEnd()
        $reader.Close()
    } finally { try { $resp.Close() } catch { } }
    $obj = $null
    try { $obj = $txt | ConvertFrom-Json } catch { }
    if ($null -eq $obj -or -not (Get-Prop $obj 'ok' $false)) {
        $err = 'не удалось сохранить файл'
        if ($null -ne $obj) {
            $e = [string](Get-Prop $obj 'error' '')
            if ($e) { $err = $e }
        }
        throw ('Не удалось отправить «' + $Name + '»: ' + $err)
    }
    $Job.bytes_total = $Size
    $Job.bytes_done = $Size
}

function Get-CleanLocalName([string]$Raw) {
    $name = [string]$Raw
    $name = ($name -replace '\\', '/').Split('/')[-1]
    $sb = New-Object System.Text.StringBuilder
    foreach ($ch in $name.ToCharArray()) {
        $code = [int]$ch
        if ($code -ge 32 -and $code -ne 127) { [void]$sb.Append($ch) }
    }
    $name = $sb.ToString()
    $name = ($name -replace '[<>:"|?*]', '_').Trim()
    $name = $name.TrimEnd([char[]]@('.', ' '))
    if (-not $name -or $name -eq '.' -or $name -eq '..') { $name = 'file' }
    $dot = $name.LastIndexOf('.')
    $stem = $name
    $ext = ''
    if ($dot -gt 0) {
        $stem = $name.Substring(0, $dot)
        $ext = $name.Substring($dot)
    }
    $first = $stem.Split('.')[0].ToUpperInvariant()
    if ($first -match '^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$') { $stem = '_' + $stem }
    $tail = 0
    if ($dot -gt 0) { $tail = $ext.Length + 1 }
    if (($stem.Length + $tail) -gt 160) { $stem = $stem.Substring(0, [Math]::Max(1, 160 - $tail)) }
    if ($dot -gt 0) { return ($stem + '.' + $ext.TrimStart('.')) }
    return $stem
}

function Get-PhoneEntries($Phone, [string]$Path) {
    $data = Invoke-PhoneJson $Phone 'GET' '/api/list' @{ path = $Path } 30
    return @(Get-Prop $data 'entries' @())
}

function Collect-PhoneItems($Phone, $Items) {
    $dirs = @()
    $files = @()
    foreach ($it in @($Items)) {
        $name = Validate-RemoteName (Get-Prop $it 'name' '')
        $path = [string](Get-Prop $it 'path' '')
        if (-not $path -or $path.StartsWith('@')) { throw 'Нельзя скачать корень памяти телефона — откройте нужную папку' }
        $isDir = [bool](Get-Prop $it 'is_dir' $false)
        if ($isDir) {
            $dirs += ,@($name)
            $stack = New-Object System.Collections.Stack
            $stack.Push(@{ path = $path; rel = @($name) })
            while ($stack.Count -gt 0) {
                $cur = $stack.Pop()
                foreach ($e in (Get-PhoneEntries $Phone $cur.path)) {
                    $en = [string](Get-Prop $e 'name' '')
                    $ep = [string](Get-Prop $e 'path' '')
                    if (-not $en -or -not $ep) { continue }
                    $rel = @($cur.rel) + @($en)
                    if ([bool](Get-Prop $e 'is_dir' $false)) {
                        $dirs += ,$rel
                        $stack.Push(@{ path = $ep; rel = $rel })
                    } else {
                        $files += @{ path = $ep; rel = $rel; size = [long](Get-Prop $e 'size' 0) }
                    }
                }
            }
        } else {
            $files += @{ path = $path; rel = @($name); size = [long](Get-Prop $it 'size' 0) }
        }
    }
    return @{ dirs = $dirs; files = $files }
}

function Receive-FileFromPhone($Phone, [string]$RemotePath, [string]$LocalDir, [string]$Name, [long]$Size, $Job, [bool]$Overwrite = $false) {
    $url = $Phone.url.TrimEnd('/') + '/api/file?token=' + [Uri]::EscapeDataString([string]$Phone.token) +
        '&path=' + [Uri]::EscapeDataString($RemotePath)
    $req = [System.Net.HttpWebRequest]::Create($url)
    $req.Method = 'GET'
    $req.Timeout = 300000
    $req.ReadWriteTimeout = 300000
    $req.Proxy = $null
    $resp = $null
    try {
        $resp = [System.Net.HttpWebResponse]$req.GetResponse()
    } catch {
        $resp = Get-ErrorResponse $_
    }
    if ($null -eq $resp) {
        throw ('Не удалось скачать «' + $Name + '»: телефон не отвечает')
    }
    $code = [int]$resp.StatusCode
    if ($code -ne 200) {
        $txt = ''
        try {
            $r = New-Object System.IO.StreamReader($resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
            $txt = $r.ReadToEnd()
            $r.Close()
        } catch { }
        try { $resp.Close() } catch { }
        $msg = 'ошибка ' + $code
        try {
            $o = $txt | ConvertFrom-Json
            $e = [string](Get-Prop $o 'error' '')
            if ($e) { $msg = $e }
        } catch { }
        throw ('Не удалось скачать «' + $Name + '»: ' + $msg)
    }
    if ($Overwrite) {
        $final = [System.IO.Path]::Combine($LocalDir, $Name)
    } else {
        $unique = Get-UniqueLocalName $LocalDir $Name
        $final = [System.IO.Path]::Combine($LocalDir, $unique)
    }
    $tmp = [System.IO.Path]::Combine($LocalDir, ('.' + (New-RandomHex 8) + '.part'))
    try {
        $fs = [System.IO.File]::Create($tmp)
        try { Copy-StreamBuffered $resp.GetResponseStream() $fs } finally { $fs.Close() }
        if ([System.IO.File]::Exists($final)) { [System.IO.File]::Delete($final) }
        [System.IO.File]::Move($tmp, $final)
    } catch {
        try { if ([System.IO.File]::Exists($tmp)) { [System.IO.File]::Delete($tmp) } } catch { }
        throw
    } finally {
        try { $resp.Close() } catch { }
    }
    $Job.bytes_total = $Size
    $Job.bytes_done = $Size
}

function Invoke-Transfer($Data) {
    $op = [string](Get-Prop $Data 'op' '')
    $backend = [string](Get-Prop $Data 'backend' '')
    $items = @(Get-Prop $Data 'items' @())
    $dest = [string](Get-Prop $Data 'dest' '')
    $cut = [bool](Get-Prop $Data 'cut' $false)
    if ($items.Count -eq 0) { throw 'Ничего не выбрано' }
    if ($backend -ne 'app' -and $backend -ne 'net') {
        throw 'В PowerShell‑версии доступны вкладки «Приложение» и «Другой ПК» (FTP и MTP не поддерживаются).'
    }
    $mode = Get-NormConflict (Get-Prop $Data 'on_conflict' '')
    if ($op -eq 'to_phone') {
        $phone = if ($backend -eq 'net') { Get-NetPhone } else { Get-AppPhone }
        $destReal = Get-RemoteRealDir $phone $dest
        $localPaths = @()
        foreach ($x in $items) { $localPaths += [string]$x }
        $files = Expand-LocalItems $localPaths
        if ($files.Count -eq 0) { throw 'Нет файлов для копирования' }
        $listingCache = @{}
        $conflicts = @()
        $conflictKeys = @{}
        foreach ($f in $files) {
            $rel = @($f.rel)
            $remoteDir = $destReal
            for ($i = 0; $i -lt $rel.Count - 1; $i++) { $remoteDir = Join-RemotePath $phone $remoteDir ([string]$rel[$i]) }
            if (-not $listingCache.ContainsKey($remoteDir)) {
                $names = @{}
                try {
                    foreach ($e in (Get-PhoneEntries $phone $remoteDir)) {
                        $en = [string](Get-Prop $e 'name' '')
                        if ($en) { $names[$en] = [bool](Get-Prop $e 'is_dir' $false) }
                    }
                } catch { }
                $listingCache[$remoteDir] = $names
            }
            $nm = [string]$rel[-1]
            $names = $listingCache[$remoteDir]
            if ($names.ContainsKey($nm)) {
                $key = $remoteDir + '|' + $nm
                if (-not $conflictKeys.ContainsKey($key)) {
                    $conflictKeys[$key] = $true
                    $conflicts += @{ dir = $remoteDir; name = $nm; is_dir = [bool]$names[$nm]; display = ($rel -join '/') }
                }
            }
        }
        if ($mode -eq 'ask' -and $conflicts.Count -gt 0) {
            $disp = @()
            foreach ($c in $conflicts) { $disp += [string]$c.display }
            return @{ ok = $true; need_conflict = $true; conflicts = @($disp) }
        }
        $skipped = 0
        $skipFiles = @()
        if ($conflicts.Count -gt 0 -and $mode -eq 'skip') {
            $bad = @{}
            foreach ($c in $conflicts) { $bad[([string]$c.dir) + '|' + [string]$c.name] = $true }
            $kept = @()
            foreach ($f in $files) {
                $rel = @($f.rel)
                $remoteDir = $destReal
                for ($i = 0; $i -lt $rel.Count - 1; $i++) { $remoteDir = Join-RemotePath $phone $remoteDir ([string]$rel[$i]) }
                if ($bad.ContainsKey($remoteDir + '|' + [string]$rel[-1])) {
                    $skipped++
                    $skipFiles += [string]$f.file
                    continue
                }
                $kept += $f
            }
            $files = $kept
            if ($files.Count -eq 0) {
                return @{ ok = $true; skipped = $skipped }
            }
        } elseif ($conflicts.Count -gt 0 -and $mode -eq 'replace') {
            foreach ($c in $conflicts) {
                if ($c.is_dir) {
                    throw ('Не удалось заменить «' + [string]$c.display + '»: ' + (Get-DevicePlace $phone) + ' уже есть папка с таким именем')
                }
            }
            $delPaths = @()
            foreach ($c in $conflicts) { $delPaths += (Join-RemotePath $phone ([string]$c.dir) ([string]$c.name)) }
            if ($delPaths.Count -gt 0) {
                [void](Invoke-PhoneJson $phone 'POST' '/api/delete' @{ path = $delPaths } 120)
            }
        }
        $cleanupPaths = @($localPaths)
        if ($skipped -gt 0) {
            $cleanupPaths = @()
            foreach ($lp in $localPaths) {
                $lf = [System.IO.Path]::GetFullPath($lp)
                $isBad = $false
                if ([System.IO.File]::Exists($lf)) {
                    foreach ($sf in $skipFiles) { if ($sf -ieq $lf) { $isBad = $true; break } }
                } else {
                    $norm = $lf.TrimEnd('\')
                    foreach ($sf in $skipFiles) {
                        if ($sf -ieq $norm -or $sf.StartsWith($norm + '\', [System.StringComparison]::OrdinalIgnoreCase)) { $isBad = $true; break }
                    }
                }
                if (-not $isBad) { $cleanupPaths += $lf }
            }
        }
        $job = New-Job 'to_phone' $files.Count
        try {
            $made = @{}
            foreach ($f in $files) {
                $rel = @($f.rel)
                $job.current = [string]$rel[-1]
                $fi = New-Object System.IO.FileInfo([string]$f.file)
                $job.bytes_total = [long]$fi.Length
                $job.bytes_done = [long]0
                $remoteDir = $destReal
                for ($i = 0; $i -lt $rel.Count - 1; $i++) {
                    $part = [string]$rel[$i]
                    $remoteDir = Join-RemotePath $phone $remoteDir $part
                    if (-not $made.ContainsKey($remoteDir)) {
                        $sp = Split-PhonePath $remoteDir
                        $parentDir = [string]$sp.parent
                        $baseName = [string]$sp.base
                        try {
                            [void](Invoke-PhoneJson $phone 'POST' '/api/mkdir' @{ path = $parentDir; name = $baseName } 30)
                        } catch {
                            if ($_.Exception.Message -notlike '*Уже существует*') {
                                throw ('Не удалось создать папку «' + $part + '» ' + (Get-DevicePlace $phone) + ': ' + $_.Exception.Message)
                            }
                        }
                        $made[$remoteDir] = $true
                    }
                }
                Send-FileToPhone $phone ([string]$f.file) $remoteDir ([string]$rel[-1]) ([long]$fi.Length) $job
                $job.done++
            }
            if ($cut -and $cleanupPaths.Count -gt 0) {
                try { [void](Invoke-LocalDelete @{ paths = $cleanupPaths }) }
                catch { throw ('Скопировано, но не удалось удалить исходное: ' + $_.Exception.Message) }
            }
            Set-JobDone $job
        } catch {
            Set-JobError $job $_.Exception.Message
        }
        $result = @{ ok = $true; job = $job.id }
        if ($skipped -gt 0) { $result.skipped = $skipped }
        return $result
    }
    if ($op -eq 'to_pc') {
        if (-not [System.IO.Path]::IsPathRooted($dest) -or -not [System.IO.Directory]::Exists($dest)) {
            throw 'Сначала откройте папку на компьютере, куда копировать'
        }
        $destPath = [System.IO.Path]::GetFullPath($dest)
        $phone = if ($backend -eq 'net') { Get-NetPhone } else { Get-AppPhone }
        foreach ($it in $items) {
            $pth = [string](Get-Prop $it 'path' '')
            if ($pth.StartsWith('@')) {
                if ($backend -eq 'net') { throw 'Откройте папку на другом компьютере — корень скачать нельзя' }
                throw 'Откройте папку внутри памяти телефона — корень скачать нельзя'
            }
        }
        $collected = Collect-PhoneItems $phone $items
        $dirs = @($collected.dirs)
        $files = @($collected.files)
        $conflicts = @()
        $seen = @{}
        foreach ($f in $files) {
            $rel = @($f.rel)
            $name = Get-CleanLocalName ([string]$rel[-1])
            $localDir = $destPath
            for ($i = 0; $i -lt $rel.Count - 1; $i++) {
                $localDir = [System.IO.Path]::Combine($localDir, (Get-CleanLocalName ([string]$rel[$i])))
            }
            $target = [System.IO.Path]::Combine($localDir, $name)
            $key = $target.ToLowerInvariant()
            if ([System.IO.Directory]::Exists($target) -or [System.IO.File]::Exists($target) -or $seen.ContainsKey($key)) {
                $conflicts += ($rel -join '/')
            }
            $seen[$key] = $true
        }
        if ($mode -eq 'ask' -and $conflicts.Count -gt 0) {
            return @{ ok = $true; need_conflict = $true; conflicts = @($conflicts) }
        }
        $skipped = 0
        $overwrite = $false
        if ($conflicts.Count -gt 0 -and $mode -eq 'skip') {
            $bad = @{}
            foreach ($n in $conflicts) { $bad[[string]$n] = $true }
            $kept = @()
            foreach ($f in $files) {
                if ($bad.ContainsKey((@($f.rel) -join '/'))) { $skipped++; continue }
                $kept += $f
            }
            $files = $kept
        } elseif ($conflicts.Count -gt 0 -and $mode -eq 'replace') {
            $overwrite = $true
            foreach ($f in $files) {
                $rel = @($f.rel)
                $name = Get-CleanLocalName ([string]$rel[-1])
                $localDir = $destPath
                for ($i = 0; $i -lt $rel.Count - 1; $i++) {
                    $localDir = [System.IO.Path]::Combine($localDir, (Get-CleanLocalName ([string]$rel[$i])))
                }
                $target = [System.IO.Path]::Combine($localDir, $name)
                if ([System.IO.Directory]::Exists($target)) {
                    throw ('Не удалось заменить «' + $name + '»: на компьютере уже есть папка с таким именем')
                }
            }
        }
        $job = New-Job 'to_pc' 0
        try {
            $job.total = $files.Count
            foreach ($rel in $dirs) {
                $target = $destPath
                foreach ($p in @($rel)) { $target = [System.IO.Path]::Combine($target, (Get-CleanLocalName ([string]$p))) }
                [void][System.IO.Directory]::CreateDirectory($target)
            }
            foreach ($f in $files) {
                $rel = @($f.rel)
                $name = Get-CleanLocalName ([string]$rel[-1])
                $job.current = $name
                $job.bytes_total = [long]$f.size
                $job.bytes_done = [long]0
                $localDir = $destPath
                for ($i = 0; $i -lt $rel.Count - 1; $i++) {
                    $localDir = [System.IO.Path]::Combine($localDir, (Get-CleanLocalName ([string]$rel[$i])))
                }
                [void][System.IO.Directory]::CreateDirectory($localDir)
                Receive-FileFromPhone $phone ([string]$f.path) $localDir $name ([long]$f.size) $job $overwrite
                $job.done++
            }
            if ($cut -and $skipped -eq 0) {
                try {
                    $pathsList = @()
                    foreach ($it in $items) {
                        $pth = [string](Get-Prop $it 'path' '')
                        if ($pth -and -not $pth.StartsWith('@')) { $pathsList += $pth }
                    }
                    if ($pathsList.Count -gt 0) {
                        [void](Invoke-PhoneJson $phone 'POST' '/api/delete' @{ path = $pathsList } 300)
                    }
                } catch { throw ('Скопировано, но не удалось удалить исходное: ' + $_.Exception.Message) }
            }
            Set-JobDone $job
        } catch {
            Set-JobError $job $_.Exception.Message
        }
        $result = @{ ok = $true; job = $job.id }
        if ($skipped -gt 0) { $result.skipped = $skipped }
        return $result
    }
    throw 'Неизвестная операция'
}

# --------------------------------------------------------------------------
# Страницы привязки
# --------------------------------------------------------------------------

function Get-PairPage([string]$Code) {
    $valid = $false
    $pair = $script:App.pair
    if ($null -ne $pair -and $Code -and $pair.code -eq $Code) {
        if (((Get-UnixNow) - $pair.created) -le $PairTtl) { $valid = $true }
    }
    if ($valid) {
        return @'
<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>faylik — подключение</title><style>:root{color-scheme:light dark}*{box-sizing:border-box}body{margin:0;padding:20px 16px;background:#f4f2ed;color:#1b1a17;font:16px/1.5 system-ui,-apple-system,'Segoe UI',Roboto,sans-serif}main{max-width:520px;margin:0 auto;background:#fff;border:1px solid #e4e0d7;border-radius:14px;padding:20px}h1{font-size:21px;margin:0 0 4px}.sub{color:#77736a;font-size:13px;margin:0 0 16px}.btn{display:block;text-align:center;background:#2563eb;color:#fff;text-decoration:none;font-weight:600;padding:14px;border-radius:12px;margin:16px 0}ol{padding-left:20px;margin:12px 0}li{margin-bottom:8px}.mut{color:#77736a;font-size:13px}@media (prefers-color-scheme:dark){body{background:#15161a;color:#ecebe7}main{background:#1e2026;border-color:#2c2f37}.sub,.mut{color:#98968f}}</style></head><body><main><h1>faylik</h1><p class="sub">Доступ к памяти телефона с компьютера</p><p>Чтобы компьютер увидел папки телефона, установите приложение:</p><a class="btn" href="/app.apk">Скачать faylik (APK)</a><ol><li>Откройте скачанный файл и разрешите установку, если телефон спросит.</li><li>Откройте приложение <b>faylik</b> и разрешите доступ к памяти.</li><li>Нажмите в приложении «Сканировать QR на компьютере» и наведите камеру на QR‑код на экране компьютера.</li></ol><p class="mut">Приложение уже установлено? Просто отсканируйте QR‑код на экране компьютера в приложении.</p></main></body></html>
'@
    }
    return @'
<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>faylik — код устарел</title><style>:root{color-scheme:light dark}*{box-sizing:border-box}body{margin:0;padding:20px 16px;background:#f4f2ed;color:#1b1a17;font:16px/1.5 system-ui,-apple-system,'Segoe UI',Roboto,sans-serif}main{max-width:520px;margin:0 auto;background:#fff;border:1px solid #e4e0d7;border-radius:14px;padding:20px}h1{font-size:21px;margin:0 0 4px}.sub{color:#77736a;font-size:13px;margin:0 0 16px}@media (prefers-color-scheme:dark){body{background:#15161a;color:#ecebe7}main{background:#1e2026;border-color:#2c2f37}.sub,.mut{color:#98968f}}</style></head><body><main><h1>faylik</h1><p class="sub">Доступ к памяти телефона с компьютера</p><p>Срок действия этого QR‑кода истёк или он уже использован.</p><p>Нажмите «Новый QR‑код» на странице проводника на компьютере и отсканируйте его снова.</p></main></body></html>
'@
}

# --------------------------------------------------------------------------
# Диспетчер API
# --------------------------------------------------------------------------

# --------------------------------------------------------------------------
# Общий доступ к компьютеру и вкладка «Другой ПК»
# --------------------------------------------------------------------------

function Get-QueryParam($Query, [string]$Name, $Default = $null) {
    if ($null -ne $Query -and $Query.ContainsKey($Name)) {
        $vals = @($Query[$Name])
        if ($vals.Count -gt 0) { return [string]$vals[0] }
    }
    return $Default
}

function Get-QueryList($Query, [string]$Name) {
    if ($null -ne $Query -and $Query.ContainsKey($Name)) { return @($Query[$Name]) }
    return @()
}

function Parse-QueryString([string]$Q) {
    $map = @{}
    if (-not $Q) { return $map }
    foreach ($pair in $Q.Split('&')) {
        if (-not $pair) { continue }
        $eq = $pair.IndexOf('=')
        $k = $pair
        $v = ''
        if ($eq -ge 0) { $k = $pair.Substring(0, $eq); $v = $pair.Substring($eq + 1) }
        try {
            $k = [Uri]::UnescapeDataString($k.Replace('+', ' '))
            $v = [Uri]::UnescapeDataString($v.Replace('+', ' '))
        } catch { }
        if (-not $map.ContainsKey($k)) { $map[$k] = @() }
        $map[$k] = @($map[$k]) + $v
    }
    return $map
}

function Get-ShareName {
    try {
        $n = [System.Environment]::MachineName
        if ($n) { return $n }
    } catch { }
    return 'Компьютер'
}

function Get-ShareUrls {
    $urls = @()
    foreach ($b in @($script:BaseUrls)) {
        if ([string]$b -match '127\.0\.0\.1' -or [string]$b -match 'localhost') { continue }
        $urls += ([string]$b).TrimEnd('/') + '/w'
    }
    return @($urls)
}

function Get-ShareStatus {
    $enabled = [bool]$script:Share.enabled
    $code = ''
    if ($enabled) { $code = [string]$script:Share.code }
    return @{
        ok = $true; enabled = $enabled; code = $code; urls = @(Get-ShareUrls);
        name = (Get-ShareName); port = [int]$script:ServerPort
    }
}

function Start-Share {
    $newToken = $false
    if (-not $script:Share.enabled) {
        $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
        try {
            $b = New-Object byte[] 4
            $rng.GetBytes($b)
            $num = [BitConverter]::ToUInt32($b, 0) % 1000000
        } finally { $rng.Dispose() }
        $script:Share.enabled = $true
        $script:Share.code = ([int]$num).ToString('000000')
        if (-not $script:Share.token) {
            $script:Share.token = New-RandomHex 18
            $newToken = $true
        }
        $script:Share.fails = @{}
    }
    if ($newToken) { Save-Pairs }
    return Get-ShareStatus
}

function Stop-Share {
    $script:Share.enabled = $false
    $script:Share.code = ''
    $script:Share.fails = @{}
    return Get-ShareStatus
}

function Get-ShareDenyMessage {
    if ($script:Share.enabled) { return 'Нет доступа' }
    return 'Доступ к компьютеру выключен'
}

function Test-ShareToken($Query, $Headers) {
    if (-not $script:Share.enabled) { return $false }
    $given = ''
    if ($null -ne $Query -and $Query.ContainsKey('token') -and @($Query['token']).Count -gt 0) { $given = [string]@($Query['token'])[0] }
    if (-not $given -and $Headers.ContainsKey('x-token')) { $given = [string]$Headers['x-token'] }
    if (-not $given) { return $false }
    return ($given -ceq [string]$script:Share.token)
}

function Invoke-ShareAuth([string]$Code, [string]$RemoteIp) {
    if (-not $script:Share.enabled) {
        return @{ status = 404; obj = @{ ok = $false; error = 'Доступ к компьютеру выключен' } }
    }
    $now = [double][DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    $fails = $script:Share.fails
    $rec = $null
    if ($fails.ContainsKey($RemoteIp)) {
        $rec = $fails[$RemoteIp]
        if ([double]$rec.until -gt $now) {
            $wait = [int]($rec.until - $now) + 1
            return @{ status = 429; obj = @{ ok = $false; error = ('Слишком много попыток. Подождите ' + $wait + ' с.') } }
        }
    }
    $given = ([string]$Code).Trim()
    if ($given -cne [string]$script:Share.code) {
        if ($null -eq $rec -or ($now - [double]$rec.since) -gt 600) { $rec = @{ count = 0; until = 0.0; since = $now } }
        $rec.count = [int]$rec.count + 1
        if ($rec.count -ge 5) { $rec.until = $now + 60.0; $rec.count = 0 }
        $fails[$RemoteIp] = $rec
        return @{ status = 403; obj = @{ ok = $false; error = 'Неверный код доступа' } }
    }
    if ($fails.ContainsKey($RemoteIp)) { $fails.Remove($RemoteIp) }
    return @{ status = 200; obj = @{ ok = $true; token = [string]$script:Share.token; name = (Get-ShareName) } }
}

function Get-ShareRoots {
    $roots = @()
    try {
        foreach ($d in [System.IO.DriveInfo]::GetDrives()) {
            if ($d.Name) { $roots += [string]$d.Name }
        }
    } catch { }
    $homeDir = [Environment]::GetFolderPath('UserProfile')
    if ($homeDir -and [System.IO.Directory]::Exists($homeDir)) { $roots += $homeDir }
    return @($roots)
}

function Test-ShareRootPath([string]$Path) {
    try { $full = [System.IO.Path]::GetFullPath($Path) } catch { return $false }
    $norm = $full.TrimEnd('\', '/').ToLowerInvariant()
    foreach ($r in (Get-ShareRoots)) {
        try { $rn = [System.IO.Path]::GetFullPath($r).TrimEnd('\', '/').ToLowerInvariant() } catch { continue }
        if ($norm -eq $rn) { return $true }
    }
    return $false
}

function Test-ShareAllowed([string]$Path) {
    try { $full = [System.IO.Path]::GetFullPath($Path) } catch { return $false }
    $norm = $full.TrimEnd('\', '/').ToLowerInvariant()
    foreach ($r in (Get-ShareRoots)) {
        try { $rn = [System.IO.Path]::GetFullPath($r).TrimEnd('\', '/').ToLowerInvariant() } catch { continue }
        if ($norm -eq $rn -or $norm.StartsWith($rn + '\') -or $norm.StartsWith($rn + '/')) { return $true }
    }
    return $false
}

function Resolve-SharePath($Raw) {
    $s = ([string]$Raw).Trim()
    if (-not $s) { throw 'Не указан путь' }
    try { $full = [System.IO.Path]::GetFullPath($s) } catch { throw 'Некорректный путь' }
    if (-not (Test-ShareAllowed $full)) { throw 'Путь вне общего доступа' }
    return $full
}

function Test-ShareTempName([string]$Name) {
    return ($Name.StartsWith('.') -and $Name.EndsWith('.part'))
}

function Get-ShareCleanName($Raw) {
    $s = ([string]$Raw) -replace '\\', '/'
    $s = $s.Split('/')[-1]
    $sb = New-Object System.Text.StringBuilder
    foreach ($ch in $s.ToCharArray()) {
        $code = [int]$ch
        if ($code -ge 32 -and $code -ne 127) { [void]$sb.Append($ch) }
    }
    $s = $sb.ToString()
    $s = ($s -replace '[<>:"|?*]', '_').Trim()
    $s = $s.TrimEnd([char[]]@('.', ' '))
    if (-not $s -or $s -eq '.' -or $s -eq '..') { throw 'Недопустимое имя' }
    $dot = $s.LastIndexOf('.')
    $stem = $s
    $ext = ''
    if ($dot -gt 0) { $stem = $s.Substring(0, $dot); $ext = $s.Substring($dot) }
    $first = $stem.Split('.')[0].ToUpperInvariant()
    if ($first -match '^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$') { $stem = '_' + $stem }
    if ($dot -gt 0) { return ($stem + $ext) }
    return $stem
}

function Get-ShareDiskInfo([string]$Path) {
    try {
        $root = [System.IO.Path]::GetPathRoot($Path)
        if (-not $root) { return $null }
        $d = New-Object System.IO.DriveInfo($root)
        if (-not $d.IsReady) { return $null }
        return @{ total = [long]$d.TotalSize; free = [long]$d.AvailableFreeSpace }
    } catch { return $null }
}

function Get-ShareRootEntries {
    $entries = @()
    try {
        foreach ($d in [System.IO.DriveInfo]::GetDrives()) {
            $root = [string]$d.Name
            if (-not $root) { continue }
            $letter = $root.TrimEnd('\')
            $label = 'Диск ' + $letter
            try { if ($d.IsReady -and $d.VolumeLabel) { $label = $d.VolumeLabel + ' (' + $letter + ')' } } catch { }
            $e = @{ name = $label; path = $root; is_dir = $true; size = 0; mtime = 0 }
            try {
                if ($d.IsReady) { $e.total = [long]$d.TotalSize; $e.free = [long]$d.AvailableFreeSpace }
            } catch { }
            $entries += $e
        }
    } catch { }
    $homeDir = [Environment]::GetFolderPath('UserProfile')
    if ($homeDir -and [System.IO.Directory]::Exists($homeDir)) {
        $e = @{ name = 'Домашняя папка'; path = $homeDir; is_dir = $true; size = 0; mtime = 0 }
        $info = Get-ShareDiskInfo $homeDir
        if ($null -ne $info) { $e.total = $info.total; $e.free = $info.free }
        $entries += $e
    }
    return @($entries)
}

function Get-ShareList($RawPath) {
    $p = ([string]$RawPath).Trim()
    if (-not $p -or $p -eq '@root') {
        return @{ ok = $true; path = '@root'; entries = @(Get-ShareRootEntries) }
    }
    $full = Resolve-SharePath $p
    if (-not [System.IO.Directory]::Exists($full)) { throw 'Это не папка' }
    $entries = @()
    try {
        foreach ($item in [System.IO.Directory]::EnumerateFileSystemEntries($full)) {
            $nm = [System.IO.Path]::GetFileName($item)
            if (Test-ShareTempName $nm) { continue }
            try {
                $attr = [System.IO.File]::GetAttributes($item)
                $isDir = (($attr -band [System.IO.FileAttributes]::Directory) -ne 0)
                if ($isDir) {
                    $dto = New-Object DateTimeOffset([System.IO.Directory]::GetLastWriteTimeUtc($item))
                    $entries += @{ name = $nm; path = $item; is_dir = $true; size = 0; mtime = [long]$dto.ToUnixTimeSeconds() }
                } else {
                    $fi = New-Object System.IO.FileInfo($item)
                    $dto = New-Object DateTimeOffset($fi.LastWriteTimeUtc)
                    $entries += @{ name = $nm; path = $fi.FullName; is_dir = $false; size = [long]$fi.Length; mtime = [long]$dto.ToUnixTimeSeconds() }
                }
            } catch { continue }
        }
    } catch {
        throw ('Не удалось прочитать папку: ' + $_.Exception.Message)
    }
    $entries = @($entries | Sort-Object @{ Expression = { if ($_.is_dir) { 0 } else { 1 } } }, @{ Expression = { $_.name.ToLowerInvariant() } })
    $result = @{ ok = $true; path = $full; entries = $entries }
    $info = Get-ShareDiskInfo $full
    if ($null -ne $info) { $result.total = $info.total; $result.free = $info.free }
    return $result
}

function Get-ShareSize($RawPath) {
    $full = Resolve-SharePath $RawPath
    if ([System.IO.File]::Exists($full)) {
        $fi = New-Object System.IO.FileInfo($full)
        return @{ ok = $true; size = [long]$fi.Length; files = 1; dirs = 0 }
    }
    if (-not [System.IO.Directory]::Exists($full)) { throw 'Не найдено' }
    $size = [long]0
    $files = 0
    $dirs = 0
    $stack = New-Object System.Collections.Stack
    $stack.Push($full)
    while ($stack.Count -gt 0) {
        $cur = [string]$stack.Pop()
        $items = @()
        try { $items = @([System.IO.Directory]::EnumerateFileSystemEntries($cur)) } catch { continue }
        foreach ($item in $items) {
            $nm = [System.IO.Path]::GetFileName($item)
            if (Test-ShareTempName $nm) { continue }
            try {
                if ([System.IO.Directory]::Exists($item)) { $dirs++; $stack.Push($item) }
                elseif ([System.IO.File]::Exists($item)) {
                    $files++
                    $size += (New-Object System.IO.FileInfo($item)).Length
                }
            } catch { continue }
        }
    }
    return @{ ok = $true; size = $size; files = $files; dirs = $dirs }
}

function Get-ShareUniqueName([string]$Dir, [string]$Name) {
    $path0 = [System.IO.Path]::Combine($Dir, $Name)
    if (-not [System.IO.File]::Exists($path0) -and -not [System.IO.Directory]::Exists($path0)) { return $Name }
    $dot = $Name.LastIndexOf('.')
    $stem = $Name
    $ext = ''
    if ($dot -gt 0) { $stem = $Name.Substring(0, $dot); $ext = $Name.Substring($dot) }
    for ($i = 1; $i -lt 1000; $i++) {
        if ($dot -gt 0) { $cand = $stem + ' (' + $i + ')' + $ext } else { $cand = $stem + ' (' + $i + ')' }
        $cp = [System.IO.Path]::Combine($Dir, $cand)
        if (-not [System.IO.File]::Exists($cp) -and -not [System.IO.Directory]::Exists($cp)) { return $cand }
    }
    return ($Name + '.' + (New-RandomHex 3))
}

function Invoke-ShareMkdir($RawPath, $RawName) {
    $name = Get-ShareCleanName $RawName
    $parent = Resolve-SharePath $RawPath
    if (-not [System.IO.Directory]::Exists($parent)) { throw 'Папка недоступна' }
    $target = [System.IO.Path]::Combine($parent, $name)
    if ([System.IO.Directory]::Exists($target) -or [System.IO.File]::Exists($target)) { throw 'Уже существует' }
    [void][System.IO.Directory]::CreateDirectory($target)
    return @{ ok = $true; path = $target }
}

function Invoke-ShareRename($RawPath, $RawName) {
    $src = Resolve-SharePath $RawPath
    if (-not [System.IO.Directory]::Exists($src) -and -not [System.IO.File]::Exists($src)) { throw 'Не найдено' }
    if (Test-ShareRootPath $src) { throw 'Нельзя переименовать корень диска' }
    $name = Get-ShareCleanName $RawName
    $parent = [System.IO.Path]::GetDirectoryName($src)
    $target = [System.IO.Path]::Combine($parent, $name)
    if ($target.ToLowerInvariant() -eq $src.ToLowerInvariant()) { return @{ ok = $true } }
    if ([System.IO.Directory]::Exists($target) -or [System.IO.File]::Exists($target)) { throw 'Уже существует' }
    if ([System.IO.Directory]::Exists($src)) { [System.IO.Directory]::Move($src, $target) }
    else { [System.IO.File]::Move($src, $target) }
    return @{ ok = $true }
}

function Remove-SharePath([string]$Full) {
    if ([System.IO.Directory]::Exists($Full)) {
        [System.IO.Directory]::Delete($Full, $true)
    } elseif ([System.IO.File]::Exists($Full)) {
        $attr = [System.IO.File]::GetAttributes($Full)
        if (($attr -band [System.IO.FileAttributes]::ReadOnly) -ne 0) {
            [System.IO.File]::SetAttributes($Full, ($attr -band (-bnot [System.IO.FileAttributes]::ReadOnly)))
        }
        [System.IO.File]::Delete($Full)
    }
}

function Invoke-ShareDelete($Paths) {
    $arr = @($Paths)
    if ($arr.Count -eq 0) { throw 'Ничего не выбрано' }
    $deleted = 0
    foreach ($raw in $arr) {
        $f = Resolve-SharePath $raw
        if (Test-ShareRootPath $f) { throw 'Нельзя удалить корень диска' }
        if (-not [System.IO.Directory]::Exists($f) -and -not [System.IO.File]::Exists($f)) { continue }
        try { Remove-SharePath $f } catch { throw ('Не удалось удалить: ' + [System.IO.Path]::GetFileName($f)) }
        $deleted++
    }
    return @{ ok = $true; deleted = $deleted }
}

function Copy-ShareTree([string]$Src, [string]$Dst) {
    if ([System.IO.Directory]::Exists($Src)) {
        [void][System.IO.Directory]::CreateDirectory($Dst)
        foreach ($child in [System.IO.Directory]::GetFileSystemEntries($Src)) {
            $nm = [System.IO.Path]::GetFileName($child)
            Copy-ShareTree $child ([System.IO.Path]::Combine($Dst, $nm))
        }
    } else {
        [System.IO.File]::Copy($Src, $Dst, $false)
    }
}

function Invoke-ShareTransfer([string]$Op, $Paths, $DestRaw) {
    if ($Op -ne 'move' -and $Op -ne 'copy') { throw 'Неизвестная операция' }
    $arr = @($Paths)
    if ($arr.Count -eq 0) { throw 'Ничего не выбрано' }
    if (-not ([string]$DestRaw).Trim()) { throw 'Не указана папка назначения' }
    $destDir = Resolve-SharePath $DestRaw
    if (-not [System.IO.Directory]::Exists($destDir)) { throw 'Папка назначения недоступна' }
    $destNorm = $destDir.TrimEnd('\', '/').ToLowerInvariant()
    $processed = 0
    foreach ($raw in $arr) {
        $src = Resolve-SharePath $raw
        $isDir = [System.IO.Directory]::Exists($src)
        if (-not $isDir -and -not [System.IO.File]::Exists($src)) { throw ('Не найдено: ' + [System.IO.Path]::GetFileName($src)) }
        if (Test-ShareRootPath $src) { throw 'Нельзя перенести корень диска' }
        $srcParent = ([System.IO.Path]::GetDirectoryName($src)).TrimEnd('\', '/').ToLowerInvariant()
        if ($srcParent -eq $destNorm) { continue }
        if ($isDir) {
            $srcNorm = $src.TrimEnd('\', '/').ToLowerInvariant()
            if ($destNorm -eq $srcNorm -or $destNorm.StartsWith($srcNorm + '\')) {
                throw ('Нельзя скопировать папку внутрь себя: ' + [System.IO.Path]::GetFileName($src))
            }
        }
        $name = Get-ShareUniqueName $destDir ([System.IO.Path]::GetFileName($src))
        $target = [System.IO.Path]::Combine($destDir, $name)
        try {
            if ($Op -eq 'move') {
                try {
                    if ($isDir) { [System.IO.Directory]::Move($src, $target) }
                    else { [System.IO.File]::Move($src, $target) }
                } catch {
                    Copy-ShareTree $src $target
                    Remove-SharePath $src
                }
            } else {
                Copy-ShareTree $src $target
            }
        } catch {
            $verb = 'скопировать'
            if ($Op -eq 'move') { $verb = 'переместить' }
            throw ('Не удалось ' + $verb + ': ' + [System.IO.Path]::GetFileName($src))
        }
        $processed++
    }
    return @{ ok = $true; processed = $processed }
}

function Get-ShareAsciiName([string]$Name) {
    $sb = New-Object System.Text.StringBuilder
    foreach ($ch in $Name.ToCharArray()) {
        $code = [int]$ch
        if ($code -ge 32 -and $code -lt 127 -and $ch -ne '"' -and $ch -ne '\') { [void]$sb.Append($ch) } else { [void]$sb.Append('_') }
    }
    $s = $sb.ToString()
    if (-not $s) { $s = 'file' }
    return $s
}

function Send-ShareFile($Stream, [string]$RawPath, [string]$Method) {
    $f = Resolve-SharePath $RawPath
    if (-not [System.IO.File]::Exists($f)) { throw 'Файл не найден' }
    $fi = New-Object System.IO.FileInfo($f)
    $name = $fi.Name
    $ascii = Get-ShareAsciiName $name
    $enc = [Uri]::EscapeDataString($name)
    $head = "HTTP/1.1 200 OK`r`nContent-Type: application/octet-stream`r`nContent-Length: $($fi.Length)`r`nContent-Disposition: attachment; filename=`"$ascii`"; filename*=UTF-8''$enc`r`nCache-Control: no-store`r`nX-Content-Type-Options: nosniff`r`nConnection: close`r`n`r`n"
    $hb = [System.Text.Encoding]::ASCII.GetBytes($head)
    $Stream.Write($hb, 0, $hb.Length)
    if ($Method -ne 'HEAD') {
        try {
            $fs = [System.IO.File]::OpenRead($f)
            try { $fs.CopyTo($Stream) } finally { $fs.Dispose() }
        } catch { }
    }
    try { $Stream.Flush() } catch { }
}

function Get-ShareUniqueZipBase($Used, [string]$Name) {
    $cand = $Name
    $dot = $Name.LastIndexOf('.')
    $stem = $Name
    $ext = ''
    if ($dot -gt 0) { $stem = $Name.Substring(0, $dot); $ext = $Name.Substring($dot) }
    $i = 1
    while ($Used.ContainsKey($cand.ToLowerInvariant())) {
        if ($dot -gt 0) { $cand = $stem + ' (' + $i + ')' + $ext } else { $cand = $stem + ' (' + $i + ')' }
        $i++
    }
    $Used[$cand.ToLowerInvariant()] = $true
    return $cand
}

function Add-ShareZipEntry($Archive, [string]$Path, [string]$EntryName) {
    if (-not (Test-ShareAllowed $Path)) { return }
    if ([System.IO.Directory]::Exists($Path)) {
        $dirName = $EntryName.TrimEnd('/') + '/'
        try {
            $de = $Archive.CreateEntry($dirName)
            $ds = $de.Open()
            $ds.Dispose()
        } catch { return }
        $kids = @()
        try { $kids = @([System.IO.Directory]::GetFileSystemEntries($Path) | Sort-Object) } catch { $kids = @() }
        foreach ($child in $kids) {
            $nm = [System.IO.Path]::GetFileName($child)
            if (Test-ShareTempName $nm) { continue }
            Add-ShareZipEntry $Archive $child ($dirName + $nm)
        }
    } elseif ([System.IO.File]::Exists($Path)) {
        $in = $null; $out = $null
        try {
            $entry = $Archive.CreateEntry($EntryName)
            $in = [System.IO.File]::OpenRead($Path)
            $out = $entry.Open()
            $in.CopyTo($out)
        } catch { } finally {
            if ($null -ne $out) { try { $out.Dispose() } catch { } }
            if ($null -ne $in) { try { $in.Dispose() } catch { } }
        }
    }
}

function Send-ShareZip($Stream, $Query) {
    $paths = @(Get-QueryList $Query 'path')
    if ($paths.Count -eq 0) { throw 'Ничего не выбрано' }
    $items = @()
    foreach ($raw in $paths) {
        $f = Resolve-SharePath $raw
        if (-not [System.IO.Directory]::Exists($f) -and -not [System.IO.File]::Exists($f)) {
            throw ('Не найдено: ' + [System.IO.Path]::GetFileName($f))
        }
        $items += $f
    }
    $zipName = ''
    if ($Query.ContainsKey('name') -and @($Query['name']).Count -gt 0) { $zipName = ([string]@($Query['name'])[0]).Trim() }
    if (-not $zipName) {
        if ($items.Count -eq 1) {
            $one = $items[0]
            if ([System.IO.Directory]::Exists($one)) { $zipName = [System.IO.Path]::GetFileName($one) + '.zip' }
            else {
                $bn = [System.IO.Path]::GetFileName($one)
                if ($bn.ToLowerInvariant().EndsWith('.zip')) { $bn = $bn.Substring(0, $bn.Length - 4) }
                $zipName = $bn + '.zip'
            }
        } else { $zipName = 'faylik-files.zip' }
    } else {
        $zipName = Get-ShareCleanName $zipName
        if (-not $zipName.ToLowerInvariant().EndsWith('.zip')) { $zipName += '.zip' }
    }
    $tmpZip = [System.IO.Path]::Combine([System.IO.Path]::GetTempPath(), ('faylik-' + (New-RandomHex 8) + '.zip'))
    try {
        $zfs = [System.IO.File]::Create($tmpZip)
        try {
            $archive = [System.IO.Compression.ZipArchive]::new($zfs, [System.IO.Compression.ZipArchiveMode]::Create, $true)
            try {
                $used = @{}
                foreach ($f in $items) {
                    $base = Get-ShareUniqueZipBase $used ([System.IO.Path]::GetFileName($f))
                    Add-ShareZipEntry $archive $f $base
                }
            } finally { $archive.Dispose() }
        } finally { $zfs.Dispose() }
        $zi = New-Object System.IO.FileInfo($tmpZip)
        $ascii = Get-ShareAsciiName $zipName
        $enc = [Uri]::EscapeDataString($zipName)
        $head = "HTTP/1.1 200 OK`r`nContent-Type: application/zip`r`nContent-Length: $($zi.Length)`r`nContent-Disposition: attachment; filename=`"$ascii`"; filename*=UTF-8''$enc`r`nCache-Control: no-store`r`nConnection: close`r`n`r`n"
        $hb = [System.Text.Encoding]::ASCII.GetBytes($head)
        $Stream.Write($hb, 0, $hb.Length)
        $rfs = [System.IO.File]::OpenRead($tmpZip)
        try { $rfs.CopyTo($Stream) } finally { $rfs.Dispose() }
        try { $Stream.Flush() } catch { }
    } catch {
        throw $_.Exception.Message
    } finally {
        try { if ([System.IO.File]::Exists($tmpZip)) { [System.IO.File]::Delete($tmpZip) } } catch { }
    }
}

function Invoke-ShareUpload($Stream, $Query, $Headers) {
    $rawPath = [string](Get-QueryParam $Query 'path' '')
    $rawName = [string](Get-QueryParam $Query 'name' '')
    $ov = [string](Get-QueryParam $Query 'overwrite' '')
    $overwrite = ($ov -eq '1' -or $ov -eq 'true')
    if (-not $Headers.ContainsKey('content-length')) { throw 'Не передан размер файла' }
    $length = [long]0
    if (-not [long]::TryParse([string]$Headers['content-length'], [ref]$length) -or $length -lt 0) { throw 'Некорректный размер файла' }
    $dirp = Resolve-SharePath $rawPath
    if (-not [System.IO.Directory]::Exists($dirp)) { throw 'Папка недоступна' }
    $name = Get-ShareCleanName $rawName
    $target = [System.IO.Path]::Combine($dirp, $name)
    if ($overwrite -and [System.IO.Directory]::Exists($target)) { throw ('На компьютере уже есть папка с таким именем: ' + $name) }
    $tmp = [System.IO.Path]::Combine($dirp, ('.' + (New-RandomHex 12) + '.part'))
    $received = [long]0
    try {
        $fs = [System.IO.File]::Create($tmp)
        try {
            $buf = New-Object byte[] 65536
            while ($received -lt $length) {
                $want = [int][Math]::Min([long]$buf.Length, ($length - $received))
                $n = $Stream.Read($buf, 0, $want)
                if ($n -le 0) { break }
                $fs.Write($buf, 0, $n)
                $received += $n
            }
        } finally { $fs.Dispose() }
        if ($received -ne $length) { throw 'Передача прервалась, файл не сохранён' }
        if ($overwrite) { $final = $target }
        else {
            $finalName = Get-ShareUniqueName $dirp $name
            $final = [System.IO.Path]::Combine($dirp, $finalName)
        }
        if ([System.IO.File]::Exists($final)) { [System.IO.File]::Delete($final) }
        [System.IO.File]::Move($tmp, $final)
        return @{ ok = $true; name = [System.IO.Path]::GetFileName($final); size = $length }
    } catch {
        try { if ([System.IO.File]::Exists($tmp)) { [System.IO.File]::Delete($tmp) } } catch { }
        throw
    }
}

function Get-NetPhone {
    if ($null -eq $script:Net.pc) {
        throw 'Другой компьютер не подключён. Откройте вкладку «Другой ПК» и укажите адрес и код доступа.'
    }
    return $script:Net.pc
}

function Get-DevicePlace($Phone) {
    if ((Get-Prop $Phone 'kind' '') -eq 'net') { return 'на компьютере' }
    return 'на телефоне'
}

function Join-RemotePath($Phone, [string]$Base, [string]$Name) {
    if ((Get-Prop $Phone 'kind' '') -eq 'net') {
        if ($Base -match '^[A-Za-z]:' -or $Base.Contains('\')) {
            return ($Base.TrimEnd('\', '/') + '\' + $Name)
        }
        return ($Base.TrimEnd('/') + '/' + $Name)
    }
    return ($Base.TrimEnd('/') + '/' + $Name)
}

function Get-RemoteRealDir($Phone, [string]$Path) {
    if ((Get-Prop $Phone 'kind' '') -eq 'net') {
        $p = ([string]$Path).Trim()
        if (-not $p -or $p.StartsWith('@')) { throw 'Откройте папку на другом компьютере (диск или «Домашнюю папку»)' }
        return $p
    }
    return Get-AppRealDir $Path
}

function Get-NetBase([string]$Raw) {
    $s = ([string]$Raw).Trim()
    if (-not $s) { throw 'Укажите адрес другого компьютера (например, http://192.168.1.10:8770/w)' }
    if ($s -notmatch '^[a-zA-Z][a-zA-Z0-9+.-]*://') { $s = 'http://' + $s }
    $uri = $null
    try { $uri = New-Object System.Uri($s) } catch { throw 'Некорректный адрес компьютера' }
    if ($uri.Scheme -ne 'http' -and $uri.Scheme -ne 'https') { throw 'Некорректный адрес компьютера' }
    $hostName = $uri.Host
    if (-not $hostName) { throw 'Некорректный адрес компьютера' }
    $port = 8770
    if (-not $uri.IsDefaultPort) { $port = $uri.Port }
    if ($port -lt 1 -or $port -gt 65535) { throw 'Некорректный адрес компьютера' }
    return @{ base = ($uri.Scheme + '://' + $hostName + ':' + $port); host = $hostName; port = $port }
}

function Get-NetSavedPublic {
    $curUrl = ''
    if ($null -ne $script:Net.pc) { $curUrl = [string]$script:Net.pc.url }
    $out = @()
    foreach ($p in @($script:Net.saved)) {
        $tok = [string](Get-Prop $p 'token' '')
        $isCur = $false
        if ($curUrl -and ([string]$p.url -eq $curUrl)) { $isCur = $true }
        $out += @{
            url = [string]$p.url; name = [string]$p.name; last = [double]$p.last;
            has_token = [bool]$tok; current = $isCur
        }
    }
    return ,$out
}

function Store-NetSaved([string]$Url, [string]$Name, [string]$Token = '') {
    if (-not $Token) {
        foreach ($p in @($script:Net.saved)) {
            if ([string]$p.url -eq $Url) { $Token = [string](Get-Prop $p 'token' ''); break }
        }
    }
    $new = @()
    foreach ($p in @($script:Net.saved)) {
        if ([string]$p.url -ne $Url) { $new += $p }
    }
    $entry = @{ url = $Url; name = $Name; last = (Get-UnixNow); token = $Token }
    $new = @($entry) + $new
    if ($new.Count -gt 10) { $new = @($new[0..9]) }
    $script:Net.saved = @($new)
    Save-Pairs
}

function Forget-NetSaved([string]$Raw) {
    $target = $Raw
    try { $target = (Get-NetBase $Raw).base } catch { }
    $before = @($script:Net.saved).Count
    $new = @()
    foreach ($p in @($script:Net.saved)) {
        if ([string]$p.url -ne $target) { $new += $p }
    }
    if (@($new).Count -ne $before) {
        $script:Net.saved = @($new)
        Save-Pairs
    }
    return @{ ok = $true; saved = (Get-NetSavedPublic) }
}

function Get-NetStatus {
    $saved = Get-NetSavedPublic
    if ($null -eq $script:Net.pc) { return @{ ok = $true; connected = $false; saved = $saved } }
    $pc = $script:Net.pc
    $h = ''
    $p = 8770
    try { $u = New-Object System.Uri([string]$pc.url); $h = $u.Host; $p = $u.Port } catch { }
    return @{ ok = $true; connected = $true; name = [string]$pc.name; host = $h; port = $p; url = [string]$pc.url; saved = $saved }
}

function Disconnect-NetPc {
    $script:Net.pc = $null
    return @{ ok = $true }
}

function Connect-NetPc([string]$Url, [string]$Code) {
    $info = Get-NetBase $Url
    $c = ([string]$Code).Trim()
    if ($c -notmatch '^\d{6}$') { throw 'Код доступа — 6 цифр с экрана проводника на другом компьютере' }
    $target = $info.base + '/api/web/auth?code=' + [Uri]::EscapeDataString($c)
    $req = [System.Net.HttpWebRequest]::Create($target)
    $req.Method = 'POST'
    $req.Timeout = 15000
    $req.ReadWriteTimeout = 15000
    $req.Proxy = $null
    $req.ContentLength = 0
    $resp = $null
    try {
        $rq = $req.GetRequestStream()
        $rq.Close()
        $resp = [System.Net.HttpWebResponse]$req.GetResponse()
    } catch {
        $resp = Get-ErrorResponse $_
    }
    if ($null -eq $resp) { throw ('Не удалось подключиться к ' + $info.host + ':' + $info.port + ': нет ответа') }
    $text = ''
    try {
        $reader = New-Object System.IO.StreamReader($resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
        $text = $reader.ReadToEnd()
        $reader.Close()
    } finally { try { $resp.Close() } catch { } }
    $obj = $null
    try { $obj = $text | ConvertFrom-Json } catch { }
    if ($null -eq $obj -or -not (Get-Prop $obj 'ok' $false)) {
        $err = 'Ошибка подключения'
        if ($null -ne $obj) {
            $e = [string](Get-Prop $obj 'error' '')
            if ($e) { $err = $e }
        }
        throw $err
    }
    $token = [string](Get-Prop $obj 'token' '')
    if (-not $token) { throw 'Другой компьютер не выдал токен доступа' }
    $name = [string](Get-Prop $obj 'name' $info.host)
    if (-not $name) { $name = $info.host }
    $script:Net.pc = @{ url = $info.base; token = $token; name = $name; kind = 'net' }
    Store-NetSaved $info.base $name $token
    return @{ ok = $true; name = $name; host = $info.host; port = $info.port; url = $info.base; saved = (Get-NetSavedPublic) }
}

function Connect-SavedNetPc([string]$RawUrl) {
    $info = Get-NetBase $RawUrl
    $entry = $null
    foreach ($p in @($script:Net.saved)) {
        if ([string]$p.url -eq $info.base) { $entry = $p; break }
    }
    if ($null -eq $entry) { throw 'Компьютер не найден в сохранённых. Введите адрес и код доступа.' }
    $token = [string](Get-Prop $entry 'token' '')
    if (-not $token) { throw 'Для этого компьютера доступ ещё не сохранялся. Введите 6‑значный код с экрана другого ПК.' }
    $target = $info.base + '/api/info'
    $req = [System.Net.HttpWebRequest]::Create($target)
    $req.Method = 'GET'
    $req.Timeout = 10000
    $req.ReadWriteTimeout = 10000
    $req.Proxy = $null
    $req.Headers.Add('X-Token', $token)
    $resp = $null
    try {
        $resp = [System.Net.HttpWebResponse]$req.GetResponse()
    } catch {
        $resp = Get-ErrorResponse $_
    }
    if ($null -eq $resp) { throw ('Не удалось подключиться к ' + $info.host + ':' + $info.port + ': нет ответа') }
    $statusCode = 0
    try { $statusCode = [int]$resp.StatusCode } catch { }
    $text = ''
    try {
        $reader = New-Object System.IO.StreamReader($resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
        $text = $reader.ReadToEnd()
        $reader.Close()
    } finally { try { $resp.Close() } catch { } }
    $obj = $null
    try { $obj = $text | ConvertFrom-Json } catch { }
    if ($null -eq $obj -or -not (Get-Prop $obj 'ok' $false)) {
        $err = 'Ошибка подключения'
        if ($null -ne $obj) {
            $e = [string](Get-Prop $obj 'error' '')
            if ($e) { $err = $e }
        }
        if ($statusCode -eq 403) {
            throw ('Сохранённый доступ не сработал: ' + $err + '. Включите «Поделиться» на том ПК или введите новый код.')
        }
        throw $err
    }
    $name = [string](Get-Prop $obj 'name' (Get-Prop $entry 'name' $info.host))
    if (-not $name) { $name = $info.host }
    $script:Net.pc = @{ url = $info.base; token = $token; name = $name; kind = 'net' }
    Store-NetSaved $info.base $name $token
    return @{ ok = $true; name = $name; host = $info.host; port = $info.port; url = $info.base; saved = (Get-NetSavedPublic) }
}

function Invoke-Dispatch([string]$Path, $Data) {
    switch ($Path) {
        '/api/local/list' { return Get-LocalList ([string](Get-Prop $Data 'path' '@home')) }
        '/api/local/mkdir' { return Invoke-LocalMkdir $Data }
        '/api/local/rename' { return Invoke-LocalRename $Data }
        '/api/local/delete' { return Invoke-LocalDelete $Data }
        '/api/local/transfer' { return Invoke-LocalTransfer $Data }
        '/api/local/open' { return Invoke-LocalOpen $Data }
        '/api/local/reveal' { return Invoke-LocalReveal $Data }
        '/api/session' {
            $backend = [string](Get-Prop $Data 'backend' '')
            if ($backend -eq 'ftp') { throw 'FTP в PowerShell‑версии недоступен — используйте вкладку «Приложение».' }
            return @{ ok = $true }
        }
        '/api/ftp/disconnect' { return @{ ok = $true } }
        '/api/mtp/devices' { throw 'USB (MTP) в PowerShell‑версии недоступен — используйте вкладку «Приложение».' }
        '/api/app/paircode' { return Make-PairCode }
        '/api/app/status' { return Get-AppStatus }
        '/api/app/disconnect' {
            $script:App.phone = $null
            $script:App.pair = $null
            $script:Auto = $false
            return @{ ok = $true }
        }
        '/api/app/pairs' { return @{ ok = $true; pairs = (Get-PairsPublic) } }
        '/api/app/connect' { return Connect-Saved ([string](Get-Prop $Data 'id' '')) }
        '/api/app/reconnect' { return Connect-Saved '' }
        '/api/app/forget' { return Invoke-Forget ([string](Get-Prop $Data 'id' '')) }
        '/api/app/paste' {
            $b = [string](Get-Prop $Data 'backend' 'app')
            if ($b -eq 'net') { return Invoke-AppPaste $Data (Get-NetPhone) }
            return Invoke-AppPaste $Data
        }
        '/api/share/status' { return Get-ShareStatus }
        '/api/share/start' { return Start-Share }
        '/api/share/stop' { return Stop-Share }
        '/api/net/status' { return Get-NetStatus }
        '/api/net/connect' {
            return Connect-NetPc ([string](Get-Prop $Data 'url' '')) ([string](Get-Prop $Data 'code' ''))
        }
        '/api/net/connect_saved' {
            return Connect-SavedNetPc ([string](Get-Prop $Data 'url' ''))
        }
        '/api/net/disconnect' { return Disconnect-NetPc }
        '/api/net/saved' { return @{ ok = $true; saved = (Get-NetSavedPublic) } }
        '/api/net/forget' { return Forget-NetSaved ([string](Get-Prop $Data 'url' '')) }
        '/api/phone/list' {
            return Invoke-PhoneList ([string](Get-Prop $Data 'backend' '')) ([string](Get-Prop $Data 'path' '@root'))
        }
        '/api/phone/size' {
            return Invoke-PhoneSize ([string](Get-Prop $Data 'backend' '')) ([string](Get-Prop $Data 'path' ''))
        }
        '/api/phone/mkdir' {
            return Invoke-PhoneMkdir ([string](Get-Prop $Data 'backend' '')) ([string](Get-Prop $Data 'path' '')) (Get-Prop $Data 'name' '')
        }
        '/api/phone/rename' {
            return Invoke-PhoneRename ([string](Get-Prop $Data 'backend' '')) ([string](Get-Prop $Data 'path' '')) (Get-Prop $Data 'new_name' '')
        }
        '/api/phone/delete' {
            return Invoke-PhoneDelete ([string](Get-Prop $Data 'backend' '')) ([string](Get-Prop $Data 'path' '')) (Get-Prop $Data 'names' @())
        }
        '/api/transfer' { return Invoke-Transfer $Data }
        '/api/job' {
            $jid = [string](Get-Prop $Data 'id' '')
            $job = $null
            if ($script:Jobs.ContainsKey($jid)) { $job = $script:Jobs[$jid] }
            return @{ ok = $true; job = $job }
        }
    }
    throw 'Неизвестный запрос'
}

# --------------------------------------------------------------------------
# HTTP-сервер (TcpListener, синхронно)
# --------------------------------------------------------------------------

function Handle-Client($Client) {
    $stream = $null
    try {
        $stream = $Client.GetStream()
        $stream.ReadTimeout = 5000
        $stream.WriteTimeout = 120000
        $headerText = Read-HeaderBlock $stream
        if (-not $headerText) { return }
        $lines = $headerText -split "`r`n"
        $first = $lines[0]
        $sp = $first.Split(' ')
        if ($sp.Length -lt 2) {
            Send-Response $stream 400 'Bad Request' 'text/plain; charset=utf-8' ([System.Text.Encoding]::UTF8.GetBytes('Некорректный запрос')) @{}
            return
        }
        $method = $sp[0].ToUpperInvariant()
        $target = $sp[1]
        $headers = @{}
        for ($i = 1; $i -lt $lines.Length; $i++) {
            $ln = $lines[$i]
            $idx = $ln.IndexOf(':')
            if ($idx -gt 0) {
                $headers[$ln.Substring(0, $idx).Trim().ToLowerInvariant()] = $ln.Substring($idx + 1).Trim()
            }
        }
        $rawPath = $target
        $queryStr = ''
        $q = $target.IndexOf('?')
        if ($q -ge 0) {
            $rawPath = $target.Substring(0, $q)
            $queryStr = $target.Substring($q + 1)
        }
        try { $rawPath = [Uri]::UnescapeDataString($rawPath) } catch { }
        $query = Parse-QueryString $queryStr
        $bodyText = ''
        $isShareUpload = ($method -eq 'POST' -and $rawPath -eq '/api/upload')
        if (-not $isShareUpload -and $headers.ContainsKey('content-length')) {
            $len = 0
            [void][int]::TryParse([string]$headers['content-length'], [ref]$len)
            if ($len -gt 4194304) {
                Send-Response $stream 400 'Bad Request' 'text/plain; charset=utf-8' ([System.Text.Encoding]::UTF8.GetBytes('Слишком большой запрос')) @{}
                return
            }
            if ($len -gt 0) {
                $stream.ReadTimeout = 30000
                $buf = New-Object byte[] $len
                $got = 0
                while ($got -lt $len) {
                    $n = $stream.Read($buf, $got, $len - $got)
                    if ($n -le 0) { break }
                    $got += $n
                }
                $bodyText = [System.Text.Encoding]::UTF8.GetString($buf, 0, $got)
            }
        }
        $remote = ''
        try { $remote = $Client.Client.RemoteEndPoint.Address.ToString() } catch { }
        $isLocal = ($remote -eq '127.0.0.1' -or $remote -eq '::1' -or $remote.StartsWith('::ffff:127.'))
        $hostHdr = ''
        if ($headers.ContainsKey('host')) { $hostHdr = ([string]$headers['host']).ToLowerInvariant() }
        $hostOk = $false
        $ci = $hostHdr.LastIndexOf(':')
        if ($ci -gt 0) {
            $hname = $hostHdr.Substring(0, $ci)
            $hport = $hostHdr.Substring($ci + 1)
            if ($hport -eq [string]$script:ServerPort) {
                if ($hname -eq '127.0.0.1' -or $hname -eq 'localhost' -or ($script:LanHosts -contains $hname)) {
                    $hostOk = $true
                }
            }
        }
        if (-not $hostOk) {
            Send-Response $stream 403 'Forbidden' 'text/plain; charset=utf-8' ([System.Text.Encoding]::UTF8.GetBytes('Доступ запрещён')) @{}
            return
        }

        if ($method -eq 'GET') {
            if ($rawPath -eq '/favicon.ico') {
                Send-Response $stream 204 'No Content' 'image/x-icon' ([byte[]]@()) @{}
                return
            }
            if ($rawPath -eq '/app.apk') {
                if (-not [System.IO.File]::Exists($ApkPath)) {
                    Send-Response $stream 404 'Not Found' 'text/plain; charset=utf-8' ([System.Text.Encoding]::UTF8.GetBytes('Файл faylik.apk не найден рядом с explorer.ps1')) @{}
                    return
                }
                $bytes = [System.IO.File]::ReadAllBytes($ApkPath)
                Send-Response $stream 200 'OK' 'application/vnd.android.package-archive' $bytes @{ 'Content-Disposition' = 'attachment; filename="faylik.apk"' }
                return
            }
            if ($rawPath.StartsWith('/pair/')) {
                $code = $rawPath.Substring(6).Trim('/')
                Send-Response $stream 200 'OK' 'text/html; charset=utf-8' ([System.Text.Encoding]::UTF8.GetBytes((Get-PairPage $code))) @{}
                return
            }
            if ($rawPath -eq '/w' -or $rawPath -eq '/w/') {
                if (-not $script:Share.enabled) {
                    Send-Response $stream 404 'Not Found' 'text/plain; charset=utf-8' ([System.Text.Encoding]::UTF8.GetBytes('Доступ к компьютеру выключен')) @{}
                    return
                }
                if (-not [System.IO.File]::Exists($WebHtmlPath)) {
                    Send-Response $stream 500 'Internal Server Error' 'text/plain; charset=utf-8' ([System.Text.Encoding]::UTF8.GetBytes('Не найден файл веб‑страницы')) @{}
                    return
                }
                $page = [System.IO.File]::ReadAllText($WebHtmlPath, [System.Text.Encoding]::UTF8)
                Send-Response $stream 200 'OK' 'text/html; charset=utf-8' ([System.Text.Encoding]::UTF8.GetBytes($page)) @{}
                return
            }
            if ($rawPath -eq '/api/info' -or $rawPath -eq '/api/list' -or $rawPath -eq '/api/size' -or $rawPath -eq '/api/file' -or $rawPath -eq '/api/zip') {
                try {
                    if (-not (Test-ShareToken $query $headers)) {
                        Send-Json $stream @{ ok = $false; error = (Get-ShareDenyMessage) } 403
                        return
                    }
                    if ($rawPath -eq '/api/info') {
                        Send-Json $stream @{ ok = $true; name = (Get-ShareName); root = '@root'; version = 1 } 200
                        return
                    }
                    if ($rawPath -eq '/api/list') {
                        Send-Json $stream (Get-ShareList ([string](Get-QueryParam $query 'path' '@root'))) 200
                        return
                    }
                    if ($rawPath -eq '/api/size') {
                        Send-Json $stream (Get-ShareSize ([string](Get-QueryParam $query 'path' ''))) 200
                        return
                    }
                    if ($rawPath -eq '/api/file') {
                        Send-ShareFile $stream ([string](Get-QueryParam $query 'path' '')) $method
                        return
                    }
                    if ($rawPath -eq '/api/zip') {
                        Send-ShareZip $stream $query
                        return
                    }
                } catch {
                    Send-Json $stream @{ ok = $false; error = $_.Exception.Message } 400
                    return
                }
            }
            if (-not $isLocal) {
                Send-Response $stream 404 'Not Found' 'text/plain; charset=utf-8' ([System.Text.Encoding]::UTF8.GetBytes('Не найдено')) @{}
                return
            }
            if ($rawPath -eq '/' -or $rawPath -eq '/index.html') {
                $page = [System.IO.File]::ReadAllText((Join-Path $StaticDir 'explorer.html'), [System.Text.Encoding]::UTF8)
                $tokenJson = ConvertTo-Json -InputObject $script:Token -Compress
                $page = $page.Replace('/*__TOKEN__*/null', $tokenJson)
                Send-Response $stream 200 'OK' 'text/html; charset=utf-8' ([System.Text.Encoding]::UTF8.GetBytes($page)) @{}
                return
            }
            if ($rawPath -eq '/static/qrcode.js') {
                $bytes = [System.IO.File]::ReadAllBytes((Join-Path $StaticDir 'qrcode.js'))
                Send-Response $stream 200 'OK' 'application/javascript; charset=utf-8' $bytes @{}
                return
            }
            Send-Response $stream 404 'Not Found' 'text/plain; charset=utf-8' ([System.Text.Encoding]::UTF8.GetBytes('Не найдено')) @{}
            return
        }

        if ($method -eq 'POST') {
            if ($rawPath -eq '/api/pair') {
                if ([string]$headers['x-faylik'] -ne 'pair') {
                    Send-Json $stream @{ ok = $false; error = 'Нет доступа' } 403
                    return
                }
                try {
                    $data = Convert-BodyJson $bodyText
                    $res = Register-Phone $data
                    Send-Json $stream $res 200
                } catch {
                    Send-Json $stream @{ ok = $false; error = $_.Exception.Message } 400
                }
                return
            }
            if ($rawPath -eq '/api/app/hello') {
                if ([string]$headers['x-faylik'] -ne 'hello') {
                    Send-Json $stream @{ ok = $false; error = 'Нет доступа' } 403
                    return
                }
                try {
                    $data = Convert-BodyJson $bodyText
                    $res = Register-Hello $data
                    Send-Json $stream $res 200
                } catch {
                    Send-Json $stream @{ ok = $false; error = $_.Exception.Message } 400
                }
                return
            }
            if ($rawPath -eq '/api/web/auth') {
                $res = Invoke-ShareAuth ([string](Get-QueryParam $query 'code' '')) $remote
                Send-Json $stream $res.obj $res.status
                return
            }
            if ($rawPath -eq '/api/mkdir' -or $rawPath -eq '/api/rename' -or $rawPath -eq '/api/delete' -or $rawPath -eq '/api/move' -or $rawPath -eq '/api/copy' -or $rawPath -eq '/api/upload') {
                try {
                    if (-not (Test-ShareToken $query $headers)) {
                        Send-Json $stream @{ ok = $false; error = (Get-ShareDenyMessage) } 403
                        return
                    }
                    if ($rawPath -eq '/api/mkdir') {
                        Send-Json $stream (Invoke-ShareMkdir ([string](Get-QueryParam $query 'path' '')) ([string](Get-QueryParam $query 'name' ''))) 200
                        return
                    }
                    if ($rawPath -eq '/api/rename') {
                        Send-Json $stream (Invoke-ShareRename ([string](Get-QueryParam $query 'path' '')) ([string](Get-QueryParam $query 'new_name' ''))) 200
                        return
                    }
                    if ($rawPath -eq '/api/delete') {
                        Send-Json $stream (Invoke-ShareDelete (Get-QueryList $query 'path')) 200
                        return
                    }
                    if ($rawPath -eq '/api/move') {
                        Send-Json $stream (Invoke-ShareTransfer 'move' (Get-QueryList $query 'path') ([string](Get-QueryParam $query 'dest_dir' ''))) 200
                        return
                    }
                    if ($rawPath -eq '/api/copy') {
                        Send-Json $stream (Invoke-ShareTransfer 'copy' (Get-QueryList $query 'path') ([string](Get-QueryParam $query 'dest_dir' ''))) 200
                        return
                    }
                    if ($rawPath -eq '/api/upload') {
                        Send-Json $stream (Invoke-ShareUpload $stream $query $headers) 200
                        return
                    }
                } catch {
                    Send-Json $stream @{ ok = $false; error = $_.Exception.Message } 400
                    return
                }
            }
            if (-not $isLocal) {
                Send-Json $stream @{ ok = $false; error = 'Нет доступа' } 403
                return
            }
            if (-not $rawPath.StartsWith('/api/')) {
                Send-Response $stream 404 'Not Found' 'text/plain; charset=utf-8' ([System.Text.Encoding]::UTF8.GetBytes('Не найдено')) @{}
                return
            }
            $givenToken = ''
            if ($headers.ContainsKey('x-token')) { $givenToken = [string]$headers['x-token'] }
            if ($givenToken -cne $script:Token) {
                Send-Json $stream @{ ok = $false; error = 'Нет доступа. Обновите страницу проводника.' } 403
                return
            }
            $data = @{}
            try { $data = Convert-BodyJson $bodyText } catch {
                Send-Json $stream @{ ok = $false; error = 'Некорректный JSON' } 400
                return
            }
            $result = $null
            try { $result = Invoke-Dispatch $rawPath $data }
            catch { $result = @{ ok = $false; error = $_.Exception.Message } }
            Send-Json $stream $result 200
            return
        }

        Send-Response $stream 405 'Method Not Allowed' 'text/plain; charset=utf-8' ([System.Text.Encoding]::UTF8.GetBytes('Метод не поддерживается')) @{}
    } finally {
        try { if ($null -ne $stream) { $stream.Close() } } catch { }
        try { $Client.Close() } catch { }
    }
}

# --------------------------------------------------------------------------
# Запуск
# --------------------------------------------------------------------------

foreach ($required in @('explorer.html', 'qrcode.js')) {
    if (-not [System.IO.File]::Exists((Join-Path $StaticDir $required))) {
        Write-Host ('Не найден файл интерфейса: ' + (Join-Path $StaticDir $required))
        exit 1
    }
}
if (-not [System.IO.File]::Exists($WebHtmlPath)) {
    Write-Host ('Не найден файл веб‑режима: ' + $WebHtmlPath)
    exit 1
}

$script:Token = New-RandomHex 18
$listener = $null
$chosenPort = 0
for ($p = $Port; $p -lt $Port + 20; $p++) {
    try {
        $l = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Any, $p)
        $l.Start(50)
        $listener = $l
        $chosenPort = $p
        break
    } catch { }
}
if ($null -eq $listener) {
    Write-Host ("Не удалось занять порт $Port–" + ($Port + 19) + '. Укажите другой: explorer-ps.bat -Port 9000')
    exit 1
}
$script:ServerPort = $chosenPort
$url = 'http://127.0.0.1:' + $chosenPort + '/'
$script:LanHosts = Get-LanAddresses
$script:BaseUrls = @()
foreach ($h in @($script:LanHosts)) { $script:BaseUrls += ('http://' + $h + ':' + $chosenPort) }
if ($script:BaseUrls.Count -eq 0) { $script:BaseUrls = @('http://127.0.0.1:' + $chosenPort) }

$script:App.pairs = Load-Pairs
$script:Net.saved = Load-NetSaved
$script:Share.token = Load-ShareToken
Invoke-Autoconnect

Write-Host ''
Write-Host '  faylik проводник (PowerShell) — файлы компьютера и память телефона'
Write-Host ('  Страница на компьютере (только с этого ПК): ' + $url)
Write-Host '  Правая панель: вкладка «Приложение» (QR‑код и приложение faylik на телефоне).'
Write-Host '  FTP и MTP в PowerShell‑версии не поддерживаются — только вкладка «Приложение».'
if (-not [System.IO.File]::Exists($ApkPath)) {
    Write-Host '  Внимание: рядом нет faylik.apk — телефон не сможет скачать приложение со страницы QR‑кода.'
}
if (@($script:App.pairs).Count -gt 0) {
    Write-Host ('  Сохранённых подключений: ' + @($script:App.pairs).Count + ' — последнее проверено автоматически.')
}
Write-Host '  Телефон и компьютер должны быть в одной сети Wi‑Fi.'
Write-Host '  Остановить: Ctrl+C'
Write-Host ''
[Console]::Out.Flush()

if (-not $NoOpen) {
    try { Start-Process $url } catch { }
}

try {
    while ($true) {
        $client = $listener.AcceptTcpClient()
        try { Handle-Client $client } catch {
            try { Write-Host ('  [ошибка запроса] ' + $_.Exception.Message) } catch { }
        }
    }
} finally {
    try { $listener.Stop() } catch { }
}
