# Transcribe one or more clips with Whisper (faster-whisper backend, CPU).
# Usage:  .\transcribe.ps1 "Natalie Hill_IMG_0184.MOV"
#         .\transcribe.ps1 *.MOV -Model small
# Outputs .srt / .vtt / .txt / .json (with word timestamps) into transcripts\
param(
    [Parameter(Mandatory, Position = 0)] [string[]] $Files,
    [string] $Model = "small",       # tiny | base | small | medium | large-v3-turbo
    [string] $Language = "en",
    # Vocabulary hint so Whisper spells project terms right (it heard "Wrapped" as "rap" without this)
    [string] $Prompt = "Spotify Wrapped, top artists, top songs, minutes listened."
)
$out = Join-Path $PSScriptRoot "transcripts"
New-Item -ItemType Directory -Force $out | Out-Null
foreach ($pattern in $Files) {
    foreach ($f in Get-ChildItem $pattern) {
        Write-Host "Transcribing $($f.Name) with $Model..."
        whisper-ctranslate2 $f.FullName --model $Model --language $Language `
            --device cpu --compute_type int8 --word_timestamps True `
            --vad_filter True --initial_prompt $Prompt --output_dir $out --output_format all
    }
}
