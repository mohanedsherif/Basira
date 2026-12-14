# Windows development setup. Works only inside .venv; global Python is left alone.
#
#   powershell -ExecutionPolicy Bypass -File scripts\dev\setup_windows.ps1            # CPU
#   powershell -ExecutionPolicy Bypass -File scripts\dev\setup_windows.ps1 -Cuda      # NVIDIA GPU
#   powershell -ExecutionPolicy Bypass -File scripts\dev\setup_windows.ps1 -Cuda -Ocr -Voices
param(
    [switch]$Cuda,
    [switch]$Ocr,
    [switch]$Voices
)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent)

$TorchVersion = '2.12.1'
$VisionVersion = '0.27.1'
$CudaTag = 'cu130'      # RTX 50-series (Blackwell) needs CUDA 12.8 or newer

if (-not (Test-Path '.venv\Scripts\python.exe')) {
    Write-Host '== Creating .venv'
    py -3 -m venv .venv
}
$py = '.\.venv\Scripts\python.exe'
& $py --version

Write-Host '== Installing dependencies'
& $py -m pip install --upgrade pip
& $py -m pip install -r requirements-dev.txt

if ($Cuda) {
    $gpu = (nvidia-smi --query-gpu=name,driver_version --format=csv,noheader) 2>$null
    if (-not $gpu) { throw 'nvidia-smi found no GPU; run without -Cuda.' }
    Write-Host "== GPU: $gpu"
    & $py -m pip install "torch==$TorchVersion+$CudaTag" "torchvision==$VisionVersion+$CudaTag" `
        --index-url "https://download.pytorch.org/whl/$CudaTag" --extra-index-url https://pypi.org/simple
}

if ($Ocr) {
    Write-Host '== Installing EasyOCR'
    # --no-deps: EasyOCR wants opencv-python-headless, which would break the debug window.
    & $py -m pip install --no-deps easyocr==1.7.2
    & $py -m pip install python-bidi pyclipper shapely scikit-image scipy pyyaml ninja
}

if ($Voices) {
    Write-Host '== Downloading offline voices'
    New-Item -ItemType Directory -Force models\piper | Out-Null
    $base = 'https://huggingface.co/rhasspy/piper-voices/resolve/main'
    foreach ($v in 'en/en_US/lessac/medium/en_US-lessac-medium', 'ar/ar_JO/kareem/medium/ar_JO-kareem-medium') {
        $name = Split-Path $v -Leaf
        foreach ($suffix in '.onnx', '.onnx.json') {
            if (-not (Test-Path "models\piper\$name$suffix")) {
                Invoke-WebRequest "$base/$v$suffix" -OutFile "models\piper\$name$suffix"
            }
        }
    }
}

if (-not (Test-Path '.env')) {
    Copy-Item .env.example .env
    Write-Host '== Created .env from .env.example'
}

Write-Host '== Checking the environment'
& $py -c "import torch; print('torch', torch.__version__, '| CUDA available:', torch.cuda.is_available())"
Write-Host '== Running the tests'
& $py -m pytest tests -q
Write-Host 'Run the app with:  $env:PYTHONPATH=''src''; .\.venv\Scripts\python.exe -m basira'
