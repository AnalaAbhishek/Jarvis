# FRIDAY's Windows speech helper: the same line protocol as native/jarvis-listen.swift on the Mac.
#   stdin  : spot | start | stop | status | quit   (one per line)
#   stdout : one JSON event per line (ready, spotting, wake, started, partial, final, stopped, status, error)
# It uses Windows' own offline recognizer (System.Speech): no audio leaves the PC.
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Speech

function Emit($o) { [Console]::Out.WriteLine(($o | ConvertTo-Json -Compress)); [Console]::Out.Flush() }

$rec = $null
foreach ($c in @('en-US', 'en-GB', 'en-IN', $null)) {
  try {
    if ($c) { $rec = New-Object System.Speech.Recognition.SpeechRecognitionEngine([Globalization.CultureInfo]$c) }
    else { $rec = New-Object System.Speech.Recognition.SpeechRecognitionEngine }
    break
  } catch { $rec = $null }
}
if (-not $rec) { Emit @{ type = 'error'; message = 'no English speech recognizer is installed (Settings > Time & language > Speech)' }; exit 1 }
try { $rec.SetInputToDefaultAudioDevice() } catch { Emit @{ type = 'error'; message = 'no microphone found, or Windows blocked it (Settings > Privacy > Microphone)' }; exit 1 }

$choices = New-Object System.Speech.Recognition.Choices
$choices.Add([string[]]@('hey friday', 'friday', 'okay friday', 'ok friday', 'hi friday', 'hello friday'))
$gb = New-Object System.Speech.Recognition.GrammarBuilder
$gb.Culture = $rec.RecognizerInfo.Culture
$gb.Append($choices)
$wake = New-Object System.Speech.Recognition.Grammar($gb)
$dictation = New-Object System.Speech.Recognition.DictationGrammar

$mode = 'idle'
function Use($g) { $rec.UnloadAllGrammars(); if ($g) { $rec.LoadGrammar($g) } }

$stdin = [Console]::In
$pending = $stdin.ReadLineAsync()
Emit @{ type = 'ready' }

while ($true) {
  if ($pending.IsCompleted) {
    $cmd = $pending.Result
    if ($null -eq $cmd) { break }               # the app closed our input: stop
    $pending = $stdin.ReadLineAsync()
    switch ($cmd.Trim()) {
      'spot'   { Use $wake; $mode = 'spot'; Emit @{ type = 'spotting'; onDevice = $true } }
      'start'  { Use $dictation; $mode = 'start'; Emit @{ type = 'started'; onDevice = $true } }
      'stop'   { if ($mode -eq 'start') { Emit @{ type = 'stopped' } }; Use $null; $mode = 'idle' }
      'status' { Emit @{ type = 'status'; auth = 'authorized'; mic = 3; onDevice = $true } }
      'quit'   { exit 0 }
    }
    continue
  }
  if ($mode -eq 'idle') { Start-Sleep -Milliseconds 100; continue }
  try { $r = $rec.Recognize([TimeSpan]::FromMilliseconds(1500)) } catch { Emit @{ type = 'error'; message = "$($_.Exception.Message)" }; $mode = 'idle'; continue }
  if (-not $r) { continue }
  if ($mode -eq 'spot' -and $r.Confidence -ge 0.55) {
    Emit @{ type = 'wake'; text = $r.Text }
    Use $null; $mode = 'idle'                    # the app takes the microphone from here, then asks to spot again
  } elseif ($mode -eq 'start' -and $r.Text) {
    Emit @{ type = 'final'; text = $r.Text }
    Emit @{ type = 'stopped' }
    Use $null; $mode = 'idle'
  }
}
