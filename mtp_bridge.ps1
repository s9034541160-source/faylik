param([Parameter(Mandatory = $true)][string]$RequestFile)
# faylik - bridge to phone storage through Windows Explorer (MTP).
# Called by explorer.py: reads a JSON request file, prints one line FAYLIK_JSON_B64:<base64 JSON>.
# Keep this file ASCII-only: Windows PowerShell 5.1 reads BOM-less scripts in the ANSI codepage.

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)

function Write-Result($obj) {
  $json = $obj | ConvertTo-Json -Depth 8 -Compress
  $b64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($json))
  [Console]::Out.WriteLine('FAYLIK_JSON_B64:' + $b64)
}

function Write-Failure([string]$msg) {
  Write-Result ([ordered]@{ ok = $false; error = $msg })
}

function Get-Items($folder) {
  $list = @()
  foreach ($it in @($folder.Items())) { $list += $it }
  return , $list
}

function Find-Child($folder, [string]$name) {
  foreach ($it in @($folder.Items())) {
    $n = ''
    try { $n = [string]$it.Name } catch { continue }
    if ($n -eq $name) { return $it }
  }
  return $null
}

function Get-ItemInfo($item) {
  $isDir = $false; $size = [int64]0; $mtime = [int64]0
  try { $isDir = [bool]$item.IsFolder } catch { }
  if (-not $isDir) { try { $size = [int64]$item.Size } catch { $size = [int64]0 } }
  try { $mtime = [int64]([DateTimeOffset]$item.ModifyDate).ToUnixTimeSeconds() } catch { $mtime = [int64]0 }
  return [ordered]@{
    name   = [string]$item.Name
    path   = [string]$item.Path
    is_dir = [bool]$isDir
    size   = [int64]$size
    mtime  = [int64]$mtime
  }
}

function Wait-FileReady([string]$path, [int64]$expectSize, [int]$seconds) {
  $deadline = (Get-Date).AddSeconds($seconds)
  while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 400
    if (Test-Path -LiteralPath $path) {
      try {
        $len = (Get-Item -LiteralPath $path -Force).Length
        if ([int64]$len -eq $expectSize) { return $true }
      } catch { }
    }
  }
  return $false
}

function Wait-FolderStable([string]$path, [int]$seconds) {
  $deadline = (Get-Date).AddSeconds($seconds)
  $prev = [int64]-1; $stable = 0
  while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 800
    if (Test-Path -LiteralPath $path) {
      $sum = [int64]0; $cnt = 0
      try {
        $files = @(Get-ChildItem -LiteralPath $path -Recurse -Force -ErrorAction SilentlyContinue)
        foreach ($f in $files) {
          if (-not $f.PSIsContainer) { $sum += [int64]$f.Length; $cnt++ }
        }
      } catch { }
      if ($sum -eq $prev) { $stable++ } else { $stable = 0; $prev = $sum }
      if ($stable -ge 2) { return $true }
    }
  }
  return $false
}

function Wait-ItemAppears($folder, [string]$name, [int64]$expectSize, [bool]$isFolder, [int]$seconds) {
  $deadline = (Get-Date).AddSeconds($seconds)
  while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 500
    $it = Find-Child $folder $name
    if ($null -ne $it) {
      if ($isFolder) { Start-Sleep -Milliseconds 1500; return $true }
      $sz = [int64]-1
      try { $sz = [int64]$it.Size } catch { }
      if ($sz -eq $expectSize) { return $true }
    }
  }
  return $false
}

try {
  $req = Get-Content -LiteralPath $RequestFile -Raw -Encoding UTF8 | ConvertFrom-Json
  $shell = New-Object -ComObject Shell.Application
  # 0x614 = FOF_SILENT(4) | FOF_NOCONFIRMATION(16) | FOF_NOCONFIRMMKDIR(0x200) | FOF_NOERRORUI(0x400)
  $COPY_FLAGS = 0x614

  function Get-Folder([string]$parsingPath) {
    $f = $shell.NameSpace($parsingPath)
    if ($null -eq $f) { throw ('Folder is not available: ' + $parsingPath) }
    return $f
  }

  switch ([string]$req.action) {
    'devices' {
      $devices = @()
      $pc = $shell.NameSpace(17)
      foreach ($item in (Get-Items $pc)) {
        try { if ($item.IsFileSystem) { continue } } catch { continue }
        $p = ''
        try { $p = [string]$item.Path } catch { }
        if ([string]::IsNullOrEmpty($p)) { continue }
        if ($p.StartsWith('\\')) { continue }
        $folder = $null
        try { $folder = $item.GetFolder } catch { $folder = $null }
        if ($null -eq $folder) { continue }
        $roots = @()
        foreach ($child in (Get-Items $folder)) {
          $isDir = $false
          try { $isDir = [bool]$child.IsFolder } catch { }
          if (-not $isDir) { continue }
          $roots += [ordered]@{ name = [string]$child.Name; path = [string]$child.Path }
        }
        $devices += [ordered]@{ name = [string]$item.Name; path = $p; roots = $roots }
      }
      Write-Result ([ordered]@{ ok = $true; devices = $devices })
    }

    'list' {
      $folder = Get-Folder ([string]$req.path)
      $entries = @()
      foreach ($item in (Get-Items $folder)) {
        $entries += (Get-ItemInfo $item)
      }
      Write-Result ([ordered]@{ ok = $true; entries = $entries })
    }

    'mkdir' {
      $folder = Get-Folder ([string]$req.path)
      $name = [string]$req.name
      $existing = Find-Child $folder $name
      if ($null -ne $existing) { throw ('Already exists on phone: ' + $name) }
      $null = $folder.NewFolder($name)
      Write-Result ([ordered]@{ ok = $true })
    }

    'delete' {
      $folder = Get-Folder ([string]$req.dir)
      $failed = @()
      foreach ($name in @($req.names)) {
        $item = Find-Child $folder ([string]$name)
        if ($null -eq $item) { continue }
        try {
          # MTP has no silent delete: Windows may ask for confirmation
          $item.InvokeVerb('Delete')
        } catch {
          $failed += [string]$name
        }
        Start-Sleep -Milliseconds 700
      }
      if ($failed.Count -gt 0) {
        Write-Result ([ordered]@{ ok = $false; error = ('Delete failed: ' + ($failed -join ', ')) })
      } else {
        Write-Result ([ordered]@{ ok = $true })
      }
    }

    'download' {
      $srcFolder = Get-Folder ([string]$req.src_dir)
      $item = Find-Child $srcFolder ([string]$req.name)
      if ($null -eq $item) { throw ('Not found on phone: ' + [string]$req.name) }
      $isDir = $false
      try { $isDir = [bool]$item.IsFolder } catch { }
      $destDir = [string]$req.dst_dir
      $destName = [string]$req.dest_name
      $destPath = Join-Path $destDir $destName
      if (Test-Path -LiteralPath $destPath) { throw ('Already exists on computer: ' + $destName) }
      $dstFolder = $shell.NameSpace($destDir)
      if ($null -eq $dstFolder) { throw ('Local folder is not available: ' + $destDir) }
      $size = [int64]0
      if (-not $isDir) { try { $size = [int64]$item.Size } catch { $size = [int64]0 } }
      $timeout = [int]$req.timeout
      if ($timeout -le 0) { $timeout = 1800 }
      $dstFolder.CopyHere($item, $COPY_FLAGS)
      if ($isDir) {
        $okWait = Wait-FolderStable $destPath $timeout
      } else {
        $okWait = Wait-FileReady $destPath $size $timeout
      }
      if (-not $okWait) { throw ('Copy from phone failed or timed out: ' + $destName) }
      Write-Result ([ordered]@{ ok = $true; dest = $destPath })
    }

    'upload' {
      $localPath = [string]$req.local_path
      if (-not (Test-Path -LiteralPath $localPath)) { throw ('Local file not found: ' + $localPath) }
      $leaf = Split-Path -Leaf $localPath
      $parent = Split-Path -Parent $localPath
      $srcFolder = $shell.NameSpace($parent)
      if ($null -eq $srcFolder) { throw ('Local folder is not available: ' + $parent) }
      $srcItem = $srcFolder.ParseName($leaf)
      if ($null -eq $srcItem) { throw ('Cannot read local item: ' + $leaf) }
      $dstFolder = Get-Folder ([string]$req.dest_dir)
      $destName = [string]$req.dest_name
      if ([string]::IsNullOrEmpty($destName)) { $destName = $leaf }
      $existing = Find-Child $dstFolder $destName
      if ($null -ne $existing) { throw ('Already exists on phone: ' + $destName) }
      $isDir = $false
      try { $isDir = [bool]$srcItem.IsFolder } catch { }
      $size = [int64]0
      if (-not $isDir) { try { $size = [int64]$srcItem.Size } catch { $size = [int64]0 } }
      $timeout = [int]$req.timeout
      if ($timeout -le 0) { $timeout = 1800 }
      $dstFolder.CopyHere($srcItem, $COPY_FLAGS)
      $okWait = Wait-ItemAppears $dstFolder $destName $size $isDir $timeout
      if (-not $okWait) { throw ('Copy to phone failed or timed out: ' + $leaf) }
      Write-Result ([ordered]@{ ok = $true })
    }

    default {
      throw ('Unknown action: ' + [string]$req.action)
    }
  }
} catch {
  Write-Failure ([string]$_.Exception.Message)
}
