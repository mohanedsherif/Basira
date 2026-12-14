# Renders sign-like test images with Windows GDI+, which shapes Arabic correctly.
#   powershell -ExecutionPolicy Bypass -File scripts\evaluation\make_ocr_samples.ps1
Add-Type -AssemblyName System.Drawing
$dir = Join-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) 'benchmarks\ocr_samples'
New-Item -ItemType Directory -Force $dir | Out-Null

# Arabic is written with escapes so this file stays plain ASCII for Windows PowerShell.
function U([int[]]$codes) { -join ($codes | ForEach-Object { [char]$_ }) }
$exit = U 0x0645,0x062E,0x0631,0x062C
$emergency = U 0x0637,0x0648,0x0627,0x0631,0x0626
$pharmacy = U 0x0635,0x064A,0x062F,0x0644,0x064A,0x0629
$open = U 0x0645,0x0641,0x062A,0x0648,0x062D
$street = U 0x0634,0x0627,0x0631,0x0639
$nile = U 0x0627,0x0644,0x0646,0x064A,0x0644
$samples = @(
    @{ file = 'en_exit.png'; language = 'en'; text = 'EMERGENCY EXIT' },
    @{ file = 'en_pharmacy.png'; language = 'en'; text = 'PHARMACY OPEN' },
    @{ file = 'en_mixed.png'; language = 'en'; text = 'Platform 2 to Cairo' },
    @{ file = 'ar_exit.png'; language = 'ar'; text = "$exit $emergency" },
    @{ file = 'ar_pharmacy.png'; language = 'ar'; text = "$pharmacy $open" },
    @{ file = 'ar_street.png'; language = 'ar'; text = "$street $nile" }
)
foreach ($s in $samples) {
    $bitmap = New-Object System.Drawing.Bitmap 900, 220
    $g = [System.Drawing.Graphics]::FromImage($bitmap)
    $g.Clear([System.Drawing.Color]::White)
    $g.TextRenderingHint = 'AntiAlias'
    $font = New-Object System.Drawing.Font 'Arial', 54, ([System.Drawing.FontStyle]::Bold)
    $format = New-Object System.Drawing.StringFormat
    $format.Alignment = 'Center'; $format.LineAlignment = 'Center'
    if ($s.language -eq 'ar') { $format.FormatFlags = 'DirectionRightToLeft' }
    $rect = New-Object System.Drawing.RectangleF 0, 0, 900, 220
    $g.DrawString($s.text, $font, [System.Drawing.Brushes]::Black, $rect, $format)
    $bitmap.Save((Join-Path $dir $s.file), [System.Drawing.Imaging.ImageFormat]::Png)
    $g.Dispose(); $bitmap.Dispose()
}
$json = $samples | ConvertTo-Json
[System.IO.File]::WriteAllText((Join-Path $dir 'samples.json'), $json, (New-Object System.Text.UTF8Encoding $false))
Write-Host "Wrote $($samples.Count) samples to $dir"
