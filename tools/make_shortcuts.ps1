# Ярлыки «Станция Gendome»: на рабочем столе и в автозагрузке.
# Запускать вне пакета Claude (через Win32_Process Create), иначе автозагрузка уйдёт в копию AppData.
$root = Split-Path -Parent $PSScriptRoot
$pyw = Join-Path $root '.venv\Scripts\pythonw.exe'
$script = Join-Path $root 'gendome_bar.pyw'
$icon = ((Join-Path $root 'gendome\icon.ico') + ',0')
$sh = New-Object -ComObject WScript.Shell
foreach ($dir in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Startup'))) {
    $lnk = $sh.CreateShortcut((Join-Path $dir 'Станция Gendome.lnk'))
    $lnk.TargetPath = $pyw
    $lnk.Arguments = '"' + $script + '"'
    $lnk.WorkingDirectory = $root
    $lnk.IconLocation = $icon
    $lnk.Description = 'Заряд и мощность станции Gendome на панели задач'
    $lnk.Save()
}
'ok' | Out-File -Encoding utf8 (Join-Path $root 'data\shortcuts.done')
