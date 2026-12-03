# Удаление «Станция Gendome»: закрывает полоску и окно, убирает ярлыки. Журналы и саму папку не трогает.
param([switch]$NoPause)

$root = Split-Path -Parent $PSScriptRoot
$script = Join-Path $root 'gendome_bar.pyw'

# Закрываем только свои процессы: pythonw/python, запущенные с gendome_bar.pyw из этой папки.
$mine = Get-CimInstance Win32_Process | Where-Object {
    ($_.Name -eq 'pythonw.exe' -or $_.Name -eq 'python.exe') -and $_.CommandLine -and $_.CommandLine.Contains($script)
}
foreach ($p in $mine) {
    try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop } catch { }
}
Write-Host "Закрыто процессов: $(@($mine).Count)"

foreach ($dir in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Startup'))) {
    $lnk = Join-Path $dir 'Станция Gendome.lnk'
    if (Test-Path $lnk) { Remove-Item $lnk -Force -Confirm:$false; Write-Host "Убран ярлык: $lnk" }
}

Write-Host ''
Write-Host 'Готово. Полоска закрыта, ярлыки убраны.' -ForegroundColor Green
Write-Host "Папку программы можно удалить вручную: $root"
Write-Host "Журналы отключений и потребления остались в «Документы\Станция Gendome»."
if (-not $NoPause) { Write-Host ''; Read-Host 'Нажми Enter, чтобы закрыть окно' | Out-Null }
