# Установка «Станция Gendome»: Python (если нет), библиотеки, ярлыки, запуск.
# Запускать двойным щелчком по «Установить.bat» в корне папки.
#   -NoShortcuts  не создавать ярлыки      -NoStart  не запускать полоску      -NoPause  не ждать Enter
param([switch]$NoShortcuts, [switch]$NoStart, [switch]$NoPause)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$venv = Join-Path $root '.venv'
$pyw = Join-Path $venv 'Scripts\pythonw.exe'
$py = Join-Path $venv 'Scripts\python.exe'
$script = Join-Path $root 'gendome_bar.pyw'

function Say($text, $color = 'Gray') { Write-Host $text -ForegroundColor $color }
function Finish($code) {
    if (-not $NoPause) { Write-Host ''; Read-Host 'Нажми Enter, чтобы закрыть окно' | Out-Null }
    exit $code
}

# Версия Python у данного exe: '3.12' или $null (заглушка Магазина Windows ничего не печатает).
function Get-PyVersion($exe, $pyArgs) {
    try {
        $out = & $exe @pyArgs -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $out -match '^\d+\.\d+$') { return "$out" }
    } catch { }
    return $null
}

# Подходящий Python: 3.12 лучше всего, годятся 3.11–3.13.
function Find-Python {
    $good = @('3.12', '3.13', '3.11')
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($v in $good) {
            if ((Get-PyVersion 'py' @("-$v")) -eq $v) { return @{ exe = 'py'; args = @("-$v") } }
        }
    }
    $paths = @()
    foreach ($v in @('312', '313', '311')) {
        $paths += Join-Path $env:LOCALAPPDATA "Programs\Python\Python$v\python.exe"
        $paths += "C:\Program Files\Python$v\python.exe"
        $paths += "C:\Python$v\python.exe"
    }
    foreach ($p in $paths) {
        if ((Test-Path $p) -and ($good -contains (Get-PyVersion $p @()))) { return @{ exe = $p; args = @() } }
    }
    if (Get-Command python -ErrorAction SilentlyContinue) {
        if ($good -contains (Get-PyVersion 'python' @())) { return @{ exe = 'python'; args = @() } }
    }
    return $null
}

# Уже запущенная полоска из этой папки (при повторной установке или обновлении) — закрываем, запустим заново.
function Stop-Mine {
    $mine = Get-CimInstance Win32_Process | Where-Object {
        ($_.Name -eq 'pythonw.exe' -or $_.Name -eq 'python.exe') -and $_.CommandLine -and $_.CommandLine.Contains($script)
    }
    foreach ($p in $mine) { try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop } catch { } }
    if (@($mine).Count) { Start-Sleep -Milliseconds 800 }
}

# Среда WebView2 (нужна окну станции; в Windows 11 есть всегда, в Windows 10 — почти всегда).
function Test-WebView2 {
    $id = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'
    foreach ($key in @("HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\$id",
                       "HKLM:\SOFTWARE\Microsoft\EdgeUpdate\Clients\$id",
                       "HKCU:\SOFTWARE\Microsoft\EdgeUpdate\Clients\$id")) {
        try {
            $pv = (Get-ItemProperty -Path $key -ErrorAction Stop).pv
            if ($pv -and $pv -ne '0.0.0.0') { return $true }
        } catch { }
    }
    return $false
}

try {
    Say 'Станция Gendome — установка' 'Green'
    Say "Папка: $root"
    Say ''

    if (-not (Test-Path $script)) { throw "Не найден gendome_bar.pyw — распакуй архив целиком и запусти установку из его папки." }
    if (-not $NoStart) { Stop-Mine }

    # 1. Python
    $python = Find-Python
    if (-not $python) {
        Say '1/4  Python не найден — ставлю Python 3.12 (это займёт пару минут)…' 'Yellow'
        if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
            throw "Нет Python и нет установщика winget. Поставь Python 3.12 с https://www.python.org/downloads/ (галочка «Add python.exe to PATH») и запусти установку ещё раз."
        }
        & winget install --id Python.Python.3.12 -e --scope user --silent --accept-package-agreements --accept-source-agreements
        $python = Find-Python
        if (-not $python) { throw "Python поставился, но не находится. Перезагрузи компьютер и запусти установку ещё раз." }
    }
    Say "1/4  Python найден: $($python.exe) $($python.args)" 'Green'

    # 2. Своё окружение с библиотеками (в папке программы, систему не трогает)
    if ((Test-Path $py) -and -not (Get-PyVersion $py @())) {
        Say '2/4  Старое окружение не работает (папку переносили с другого ПК?) — пересоздаю…' 'Yellow'
        Remove-Item $venv -Recurse -Force -Confirm:$false
    }
    if (-not (Test-Path $py)) {
        Say '2/4  Создаю окружение…'
        & $python.exe @($python.args) -m venv $venv
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path $py)) { throw 'Не получилось создать окружение Python (.venv).' }
    } else {
        Say '2/4  Окружение уже есть'
    }
    Say '3/4  Ставлю библиотеки (нужен интернет)…'
    & $py -m pip install --disable-pip-version-check --quiet -r (Join-Path $root 'requirements.txt')
    if ($LASTEXITCODE -ne 0) { throw 'Не получилось поставить библиотеки. Проверь интернет и запусти установку ещё раз.' }
    & $py -c "import tkinter"
    if ($LASTEXITCODE -ne 0) { throw 'В этом Python нет Tk (tkinter). Переустанови Python 3.12 с python.org, оставив галочку «tcl/tk and IDLE», удали папку .venv и запусти установку ещё раз.' }
    & $py -c "import bleak, Crypto, PIL, webview, clr"
    if ($LASTEXITCODE -ne 0) { throw 'Библиотеки поставились, но не загружаются.' }
    Say '     Библиотеки на месте' 'Green'

    if (-not (Test-WebView2)) {
        Say '     Нет среды WebView2 (нужна окну станции) — пробую поставить…' 'Yellow'
        if (Get-Command winget -ErrorAction SilentlyContinue) {
            & winget install --id Microsoft.EdgeWebView2Runtime -e --silent --accept-package-agreements --accept-source-agreements
        }
        if (-not (Test-WebView2)) {
            Say '     WebView2 не поставилась. Полоска будет работать, а окно станции (по щелчку) — нет.' 'Yellow'
            Say '     Скачай «Evergreen Bootstrapper» с https://developer.microsoft.com/microsoft-edge/webview2/ и поставь.' 'Yellow'
        }
    }
    try {
        $bt = @(Get-PnpDevice -Class Bluetooth -Status OK -ErrorAction Stop)
        if (-not $bt.Count) { Say '     Внимание: на этом ПК не видно включённого Bluetooth — без него станция не найдётся.' 'Yellow' }
    } catch { }

    # 3. Ярлыки: рабочий стол и автозагрузка
    if (-not $NoShortcuts) {
        $sh = New-Object -ComObject WScript.Shell
        foreach ($dir in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Startup'))) {
            $lnk = $sh.CreateShortcut((Join-Path $dir 'Станция Gendome.lnk'))
            $lnk.TargetPath = $pyw
            $lnk.Arguments = '"' + $script + '"'
            $lnk.WorkingDirectory = $root
            $lnk.IconLocation = ((Join-Path $root 'gendome\icon.ico') + ',0')
            $lnk.Description = 'Заряд и мощность станции Gendome на панели задач'
            $lnk.Save()
        }
        Say '4/4  Ярлык «Станция Gendome» — на рабочем столе и в автозагрузке' 'Green'
    } else {
        Say '4/4  Ярлыки пропущены'
    }

    # 4. Запуск
    if (-not $NoStart) {
        Start-Process -FilePath $pyw -ArgumentList ('"' + $script + '"') -WorkingDirectory $root
        Say ''
        Say 'Готово. Полоска появится на панели задач слева от часов через несколько секунд.' 'Green'
        Say 'Сначала в ней прочерки — станция ищется по Bluetooth до минуты.'
        Say 'Если прочерки остаются: включи Bluetooth на ПК и на станции и закрой приложение Gendome на телефоне.'
    } else {
        Say ''
        Say 'Готово (без запуска).' 'Green'
    }
    Finish 0
} catch {
    Say ''
    Say "Ошибка: $($_.Exception.Message)" 'Red'
    Say 'Сделай снимок этого окна и покажи Claude — он подскажет, что делать.'
    Finish 1
}
