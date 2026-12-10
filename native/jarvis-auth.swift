// Asks macOS to authenticate the owner (Touch ID, or the Mac password as fallback).
// Exit 0 = authenticated, 1 = refused / unavailable. Fails closed.
import Foundation
import LocalAuthentication

let reason = CommandLine.arguments.dropFirst().first ?? "Confirm a JARVIS action"
let ctx = LAContext()
var err: NSError?
guard ctx.canEvaluatePolicy(.deviceOwnerAuthentication, error: &err) else { exit(1) }
let sem = DispatchSemaphore(value: 0)
var ok = false
ctx.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason) { success, _ in
    ok = success
    sem.signal()
}
sem.wait()
exit(ok ? 0 : 1)
