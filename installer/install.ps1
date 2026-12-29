# Installs MTSmartMinutes beside this script. Every step checks first, so running again repairs.
param(
    [string]$DataDir,          # where recordings, models and results are kept
    [string]$PythonTag = "3.13"
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
try { [Console]::OutputEncoding = New-Object Text.UTF8Encoding $false } catch { }  # Thai in a log
$App = Split-Path -Parent $PSScriptRoot
$Runtime = Join-Path $App "runtime"
$Python = Join-Path $Runtime "python.exe"
$Done = Join-Path $Runtime "installed.ok"
$UserConfig = Join-Path $App "config\user.toml"
# Packages that belong to another Python on this machine must not mix in.
$env:PYTHONNOUSERSITE = "1"; $env:PYTHONPATH = $null; $env:PYTHONHOME = $null
$env:PYTHONUTF8 = "1"; $env:PIP_DISABLE_PIP_VERSION_CHECK = "1"

function Write-Step($Text) { Write-Host "`n== $Text" -ForegroundColor Cyan }
function Stop-Install($Text) {
    Write-Host "`nติดตั้งไม่สำเร็จ: $Text" -ForegroundColor Red
    exit 1
}
function Test-Python {
    if (-not (Test-Path -LiteralPath $Python)) { return $false }
    & $Python -c "import pip, sys; sys.exit(sys.version_info[:2] != tuple(map(int, '$PythonTag'.split('.'))))"
    return $LASTEXITCODE -eq 0
}
function Test-Hash($Path, $Hash) {
    return (Test-Path -LiteralPath $Path) -and (Get-FileHash -LiteralPath $Path).Hash -eq $Hash
}
function Get-Model($Hash, $To, $Url) {
    if (Test-Hash $To $Hash) { return }
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $To) | Out-Null
    $Part = "$To.part"
    $File = Split-Path -Leaf $To
    foreach ($Try in 1, 2) {
        Write-Host "ดาวน์โหลด $File"
        # Goes on where an earlier download stopped.
        & "$env:SystemRoot\System32\curl.exe" -fL --progress-bar --retry 5 --connect-timeout 30 -C - -o $Part $Url
        $Result = $LASTEXITCODE
        if (Test-Hash $Part $Hash) {
            Move-Item -LiteralPath $Part -Destination $To -Force
            return
        }
        # 22 and 33: the server cannot go on from this part. Anything else is the network.
        if ($Result -notin 0, 22, 33) { break }
        Remove-Item -LiteralPath $Part -ErrorAction SilentlyContinue
    }
    Stop-Install "ดาวน์โหลด $File ไม่ได้ ตรวจอินเทอร์เน็ตแล้วรัน install.bat ใหม่ จะโหลดต่อจากที่ค้าง"
}

try {
    Write-Step "1/6 ตรวจเครื่อง"
    if (-not [Environment]::Is64BitOperatingSystem) { Stop-Install "ต้องใช้ Windows 64 บิต" }
    if ($App.Length -gt 90) {
        Stop-Install "ที่อยู่โฟลเดอร์ยาวเกินไป ย้ายไปที่สั้นกว่านี้ เช่น D:\MTSmartMinutes"
    }
    if (-not (Test-Path "$env:SystemRoot\System32\msvcp140.dll")) {
        Stop-Install ("ไม่มี Microsoft Visual C++ Redistributable ติดตั้งด้วยคำสั่งนี้ แล้วรัน install.bat ใหม่`n" +
            "    winget install --id Microsoft.VCRedist.2015+.x64")
    }
    $Free = (New-Object IO.DriveInfo ([IO.Path]::GetPathRoot($App))).AvailableFreeSpace / 1GB
    if (-not (Test-Path $Done) -and $Free -lt 3) {
        Stop-Install "ไดรฟ์ของโปรแกรมมีที่ว่าง $([math]::Round($Free, 1)) GB ต้องมีอย่างน้อย 3 GB"
    }
    $Manager = @("pymanager.exe", "$env:LOCALAPPDATA\Microsoft\WindowsApps\pymanager.exe",
        "$env:ProgramFiles\PyManager\pymanager.exe") |
        Where-Object { Get-Command $_ -ErrorAction SilentlyContinue } | Select-Object -First 1
    if (-not $Manager -and -not (Test-Python)) {
        Stop-Install ("ไม่พบ Python install manager ติดตั้งจาก https://www.python.org/downloads/ แล้วรัน install.bat ใหม่")
    }
    Write-Host "ผ่าน"

    Write-Step "2/6 เลือกที่เก็บข้อมูล"
    if (Test-Path -LiteralPath $UserConfig) {
        Write-Host "ใช้ค่าเดิมใน $UserConfig"
    }
    else {
        $Default = Join-Path ([IO.Path]::GetPathRoot($App)) "MTSmartMinutes-data"
        if (-not $DataDir) {
            Write-Host "โฟลเดอร์นี้เก็บฐานข้อมูล ข้อความที่ถอด และโมเดล ใช้ที่ว่างอย่างน้อย 2 GB"
            $DataDir = Read-Host "กด Enter เพื่อใช้ $Default หรือพิมพ์ที่อื่น"
            if (-not $DataDir) { $DataDir = $Default }
        }
        $DataDir = $DataDir.Trim().Trim('"')
        if ($DataDir -notmatch '^[A-Za-z]:[\\/][\x20-\x7E]+$') {
            Stop-Install "ที่เก็บข้อมูลต้องเป็นที่อยู่เต็มและใช้อักษรอังกฤษ เช่น D:\MTSmartMinutes-data"
        }
        New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
    }

    Write-Step "3/6 เตรียม Python $PythonTag สำหรับโปรแกรมนี้โดยเฉพาะ"
    if (Test-Python) { Write-Host "มีแล้ว" }
    else {
        & $Manager install -y --force --target="$Runtime" $PythonTag
        if ($LASTEXITCODE -ne 0 -or -not (Test-Python)) {
            Stop-Install "เตรียม Python ไม่ได้ ตรวจอินเทอร์เน็ตแล้วรัน install.bat ใหม่"
        }
    }
    Remove-Item -LiteralPath $Done -ErrorAction SilentlyContinue

    Write-Step "4/6 ติดตั้งส่วนประกอบ (ดาวน์โหลดครั้งแรก อาจใช้เวลาหลายนาที)"
    & $Python -m pip install --no-warn-script-location -c "$App\constraints.txt" -e "$App[ffmpeg]"
    if ($LASTEXITCODE -ne 0) {
        Stop-Install "ดาวน์โหลดส่วนประกอบไม่ได้ ตรวจอินเทอร์เน็ตแล้วรัน install.bat ใหม่"
    }
    if (-not (Test-Path -LiteralPath $UserConfig)) {
        $Ffmpeg = & $Python -c "import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())"
        if ($LASTEXITCODE -ne 0) { Stop-Install "ไม่พบ FFmpeg ที่เพิ่งติดตั้ง" }
        $Toml = "[app]`r`ndata_dir = `"$($DataDir.Replace('\', '/'))`"`r`n`r`n" +
            "[audio]`r`nffmpeg = `"$($Ffmpeg.Replace('\', '/'))`"`r`n"
        [IO.File]::WriteAllText($UserConfig, $Toml)   # UTF-8 without a mark, as TOML wants
    }

    Write-Step "5/6 ดาวน์โหลดโมเดล (ราว 550 MB ครั้งแรกครั้งเดียว)"
    $Data = & $Python -c "from mtsmartminutes.core.config import load_config; print(load_config().app.data_dir)"
    if ($LASTEXITCODE -ne 0) { Stop-Install "ค่าใน $UserConfig ไม่ถูกต้อง" }
    $List = Get-Content -LiteralPath "$App\installer\models.txt" | Where-Object { $_ -notlike '#*' }
    foreach ($Line in $List) {
        $Hash, $Name, $Url = $Line -split '  '
        Get-Model $Hash (Join-Path $Data "models\$($Name.Replace('/', '\'))") $Url
    }
    Write-Host "ครบ"

    Write-Step "6/6 ลองใช้งานจริง"
    & $Python -m mtsmartminutes.cli check
    if ($LASTEXITCODE -ne 0) { Stop-Install "มีส่วนที่ยังใช้ไม่ได้ ดูรายการด้านบน" }
    [IO.File]::WriteAllText($Done, (Get-Date -Format s))
    Write-Host "`nติดตั้งเสร็จแล้ว เปิดโปรแกรมด้วย startUI.bat" -ForegroundColor Green
}
catch {
    Stop-Install $_.Exception.Message
}
