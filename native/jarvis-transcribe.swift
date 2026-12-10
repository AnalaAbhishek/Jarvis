// jarvis-transcribe <audio file>
// Transcribes one recorded voice note with Apple's speech recognizer, on this Mac when the language supports it.
// Prints one JSON line: {"ok":true,"text":"…","onDevice":true} or {"ok":false,"error":"…"}. The audio file is never kept.
import Foundation
import Speech

func emit(_ obj: [String: Any]) {
  if let data = try? JSONSerialization.data(withJSONObject: obj), let s = String(data: data, encoding: .utf8) { print(s) }
  fflush(stdout)
}

let args = CommandLine.arguments
guard args.count >= 2 else {
  emit(["ok": false, "error": "usage: jarvis-transcribe <audio file>"])
  exit(2)
}
let url = URL(fileURLWithPath: args[1])
let recognizer = SFSpeechRecognizer(locale: Locale(identifier: Locale.current.identifier)) ?? SFSpeechRecognizer(locale: Locale(identifier: "en-US"))

func run(_ rec: SFSpeechRecognizer) {
  let req = SFSpeechURLRecognitionRequest(url: url)
  req.shouldReportPartialResults = false
  req.addsPunctuation = true
  if rec.supportsOnDeviceRecognition { req.requiresOnDeviceRecognition = true }
  rec.recognitionTask(with: req) { result, error in
    if let r = result, r.isFinal {
      emit(["ok": true, "text": r.bestTranscription.formattedString, "onDevice": rec.supportsOnDeviceRecognition])
      exit(0)
    }
    if let e = error {
      emit(["ok": false, "error": e.localizedDescription])
      exit(1)
    }
  }
}

guard let rec = recognizer, rec.isAvailable else {
  emit(["ok": false, "error": "speech recognition is not available on this Mac"])
  exit(1)
}
SFSpeechRecognizer.requestAuthorization { status in
  guard status == .authorized else {
    emit(["ok": false, "error": "Speech Recognition permission not granted (System Settings → Privacy & Security → Speech Recognition)"])
    exit(1)
  }
  DispatchQueue.main.async { run(rec) }
}
DispatchQueue.main.asyncAfter(deadline: .now() + 90) {
  emit(["ok": false, "error": "transcription timed out"])
  exit(1)
}
RunLoop.main.run()
