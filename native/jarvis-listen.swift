// On-device speech recognition for FRIDAY. Talks JSON lines on stdout; reads "start" | "spot" | "stop" | "status" | "quit" on stdin.
// "spot" is the wake word: it listens for an utterance that begins "Friday" or "Hey Friday" and reports only that (never anything else it hears).
// Audio never leaves the machine: recognition is forced on-device whenever the system supports it.
import AVFoundation
import Foundation
import Speech

func emit(_ obj: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: obj), let s = String(data: data, encoding: .utf8) else { return }
    print(s)
    fflush(stdout)
}

func authName(_ s: SFSpeechRecognizerAuthorizationStatus) -> String {
    switch s {
    case .authorized: return "authorized"
    case .denied: return "denied"
    case .restricted: return "restricted"
    case .notDetermined: return "not-determined"
    @unknown default: return "unknown"
    }
}

let recognizer = SFSpeechRecognizer(locale: Locale(identifier: Locale.current.identifier)) ?? SFSpeechRecognizer(locale: Locale(identifier: "en-US"))
let engine = AVAudioEngine()
var request: SFSpeechAudioBufferRecognitionRequest?
var task: SFSpeechRecognitionTask?
var active = false
var lastText = ""
var lastChange = Date()
var endpointTimer: Timer?
// Wake-word spotting. Everything heard that does not begin with the wake phrase is dropped in this process and never reported.
var spotting = false
var spotWanted = false
var spotHit = false
var spotText = ""
var spotTimer: Timer?
var spotRotate: Timer?
let wakeLeads: Set<String> = ["hey", "hi", "ok", "okay", "hello", "yo"]

/// True when the utterance starts with "Friday" or "Hey Friday" (punctuation and case ignored).
func isWake(_ text: String) -> Bool {
    let words = text.lowercased().components(separatedBy: CharacterSet.letters.inverted).filter { !$0.isEmpty }
    guard !words.isEmpty else { return false }
    let i = wakeLeads.contains(words[0]) ? 1 : 0
    return i < words.count && words[i] == "friday"
}

func stopAudio() {
    endpointTimer?.invalidate()
    endpointTimer = nil
    if engine.isRunning {
        engine.stop()
        engine.inputNode.removeTap(onBus: 0)
    }
    request?.endAudio()
}

func finish(emitFinal: Bool) {
    guard active else { return }
    active = false
    stopAudio()
    task?.cancel()
    task = nil
    request = nil
    if emitFinal { emit(["type": "final", "text": lastText]) }
    emit(["type": "stopped"])
    lastText = ""
}

func begin() {
    guard !active else { return }
    guard let rec = recognizer, rec.isAvailable else { emit(["type": "error", "message": "speech recognizer unavailable"]); return }
    let req = SFSpeechAudioBufferRecognitionRequest()
    req.shouldReportPartialResults = true
    req.taskHint = .dictation
    if rec.supportsOnDeviceRecognition { req.requiresOnDeviceRecognition = true }
    if #available(macOS 13.0, *) { req.addsPunctuation = true }
    request = req
    lastText = ""
    lastChange = Date()
    let input = engine.inputNode
    let fmt = input.outputFormat(forBus: 0)
    input.installTap(onBus: 0, bufferSize: 2048, format: fmt) { buf, _ in req.append(buf) }
    engine.prepare()
    do { try engine.start() } catch {
        input.removeTap(onBus: 0)
        emit(["type": "error", "message": "audio engine: \(error.localizedDescription)"])
        return
    }
    active = true
    emit(["type": "started", "onDevice": rec.supportsOnDeviceRecognition])
    task = rec.recognitionTask(with: req) { result, error in
        if let r = result {
            let t = r.bestTranscription.formattedString
            if t != lastText { lastText = t; lastChange = Date(); emit(["type": "partial", "text": t]) }
            if r.isFinal { finish(emitFinal: true) }
        } else if error != nil && active {
            // "No speech detected" arrives as an error after a timeout: report it as an empty final.
            finish(emitFinal: false)
        }
    }
    // Endpointing: once speech has begun, ~1.3 s of no change means the user has finished.
    endpointTimer = Timer.scheduledTimer(withTimeInterval: 0.2, repeats: true) { _ in
        if active && !lastText.isEmpty && Date().timeIntervalSince(lastChange) > 1.3 { finish(emitFinal: true) }
    }
}

func endSpot() {
    spotting = false
    spotHit = false
    spotText = ""
    spotTimer?.invalidate(); spotTimer = nil
    spotRotate?.invalidate(); spotRotate = nil
    guard active else { return }
    active = false
    stopAudio()
    task?.cancel()
    task = nil
    request = nil
}

/// Recognition ends by itself after about a minute (or on silence): start a fresh one so the wake word is always being listened for.
func recycleSpot() {
    endSpot()
    DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { if spotWanted { beginSpot() } }
}

func fireSpot() {
    let text = spotText
    endSpot()
    spotWanted = false  // the app decides when to listen for the wake word again
    emit(["type": "wake", "text": text])
}

func beginSpot() {
    guard !active, spotWanted else { return }
    guard let rec = recognizer, rec.isAvailable else { spotWanted = false; emit(["type": "error", "message": "speech recognizer unavailable"]); return }
    let req = SFSpeechAudioBufferRecognitionRequest()
    req.shouldReportPartialResults = true
    if rec.supportsOnDeviceRecognition { req.requiresOnDeviceRecognition = true }
    request = req
    spotText = ""
    spotHit = false
    lastChange = Date()
    let input = engine.inputNode
    let fmt = input.outputFormat(forBus: 0)
    input.installTap(onBus: 0, bufferSize: 2048, format: fmt) { buf, _ in req.append(buf) }
    engine.prepare()
    do { try engine.start() } catch {
        input.removeTap(onBus: 0)
        spotWanted = false
        emit(["type": "error", "message": "audio engine: \(error.localizedDescription)"])
        return
    }
    active = true
    spotting = true
    emit(["type": "spotting", "onDevice": rec.supportsOnDeviceRecognition])
    task = rec.recognitionTask(with: req) { result, error in
        DispatchQueue.main.async {
            guard spotting, request === req else { return }
            if let r = result {
                let t = r.bestTranscription.formattedString
                if t != spotText { spotText = t; lastChange = Date(); spotHit = isWake(t) }
                if r.isFinal || error != nil { if spotHit { fireSpot() } else { recycleSpot() } }
            } else if error != nil {
                if spotHit { fireSpot() } else { recycleSpot() }
            }
        }
    }
    // The wake phrase has been heard; give the speaker a moment to finish so a command that follows it ("Friday, open Chrome") arrives with it.
    spotTimer = Timer.scheduledTimer(withTimeInterval: 0.15, repeats: true) { _ in
        if spotting && spotHit && Date().timeIntervalSince(lastChange) > 0.9 { fireSpot() }
    }
    spotRotate = Timer.scheduledTimer(withTimeInterval: 45, repeats: false) { _ in
        if spotting && !spotHit { recycleSpot() }
    }
}

func handle(_ cmd: String) {
    switch cmd {
    case "status":
        emit(["type": "status", "auth": authName(SFSpeechRecognizer.authorizationStatus()), "mic": AVCaptureDevice.authorizationStatus(for: .audio).rawValue, "onDevice": recognizer?.supportsOnDeviceRecognition ?? false])
    case "spot":
        spotWanted = true
        if spotting { break }
        if SFSpeechRecognizer.authorizationStatus() == .notDetermined {
            SFSpeechRecognizer.requestAuthorization { s in
                DispatchQueue.main.async {
                    emit(["type": "auth", "status": authName(s)])
                    if s == .authorized { beginSpot() } else { spotWanted = false }
                }
            }
        } else if SFSpeechRecognizer.authorizationStatus() == .authorized {
            beginSpot()
        } else {
            spotWanted = false
            emit(["type": "auth", "status": authName(SFSpeechRecognizer.authorizationStatus())])
        }
    case "start":
        spotWanted = false
        if spotting { endSpot() }
        if SFSpeechRecognizer.authorizationStatus() == .notDetermined {
            SFSpeechRecognizer.requestAuthorization { s in
                DispatchQueue.main.async {
                    emit(["type": "auth", "status": authName(s)])
                    if s == .authorized { begin() }
                }
            }
        } else if SFSpeechRecognizer.authorizationStatus() == .authorized {
            begin()
        } else {
            emit(["type": "auth", "status": authName(SFSpeechRecognizer.authorizationStatus())])
        }
    case "stop":
        spotWanted = false
        if spotting { endSpot() }
        if active { lastText = ""; finish(emitFinal: false) }
    case "quit":
        exit(0)
    default:
        break
    }
}

emit(["type": "ready"])
DispatchQueue.global().async {
    while let line = readLine() {
        let cmd = line.trimmingCharacters(in: .whitespacesAndNewlines)
        DispatchQueue.main.async { handle(cmd) }
    }
    exit(0)
}
RunLoop.main.run()
