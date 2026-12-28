# Reads tests/data/synthetic.txt aloud with the Windows Thai voice into <OutFile>.
param([Parameter(Mandatory)][string]$OutFile)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Media.SpeechSynthesis.SpeechSynthesizer, Windows.Media.SpeechSynthesis, ContentType = WindowsRuntime] | Out-Null
$voice = [Windows.Media.SpeechSynthesis.SpeechSynthesizer]::AllVoices |
    Where-Object { $_.Language -eq 'th-TH' } | Select-Object -First 1
if ($null -eq $voice) { throw 'Install the Thai voice in Windows speech settings first.' }
$synthesizer = New-Object Windows.Media.SpeechSynthesis.SpeechSynthesizer
$synthesizer.Voice = $voice
$text = [IO.File]::ReadAllText("$PSScriptRoot\..\tests\data\synthetic.txt", [Text.Encoding]::UTF8)
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1
$task = $asTask.MakeGenericMethod([Windows.Media.SpeechSynthesis.SpeechSynthesisStream]).Invoke(
    $null, @($synthesizer.SynthesizeTextToStreamAsync($text)))
$source = [IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($task.GetAwaiter().GetResult())
$target = [IO.File]::Create($OutFile)
try { $source.CopyTo($target) } finally { $target.Close() }
