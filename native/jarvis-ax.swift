// jarvis-ax: drive app controls through the macOS Accessibility API (semantic elements, not screen coordinates).
//   jarvis-ax trusted [--prompt]          is JARVIS allowed to use Accessibility? (--prompt opens the system request)
//   jarvis-ax tree <app>                  controls in the app's front window: [{id, role, title, value, enabled}]
//   jarvis-ax press <app> <@id|text>      press a control by @id (from tree) or by its visible name
//   jarvis-ax set <app> <@id|text> <text> put text in a field, then read it back
//   jarvis-ax menu <app> <item> [<item>…] choose a menu item, e.g. menu Safari File "New Window"
//   jarvis-ax activate <app>              bring the app to the front and confirm it is frontmost
//   jarvis-ax focused <app>               the focused element: role, label, value (to check typing)
//   jarvis-ax typetext <app> <text>       type text into the app's focused field (refuses unless the app is frontmost)
//   jarvis-ax key <app> <combo>           press a key: return, tab, escape, cmd+n, cmd+f, … (same frontmost rule)
// Prints one JSON object. Needs Accessibility permission for the app that started JARVIS (System Settings → Privacy & Security).
import AppKit
import ApplicationServices
import Foundation

func emit(_ o: [String: Any]) {
  if let d = try? JSONSerialization.data(withJSONObject: o), let s = String(data: d, encoding: .utf8) { print(s) }
  fflush(stdout)
}
func fail(_ msg: String, _ extra: [String: Any] = [:]) -> Never {
  emit(["ok": false, "error": msg].merging(extra) { a, _ in a })
  exit(1)
}

func attr(_ el: AXUIElement, _ name: String) -> AnyObject? {
  var v: CFTypeRef?
  return AXUIElementCopyAttributeValue(el, name as CFString, &v) == .success ? v : nil
}
func str(_ el: AXUIElement, _ name: String) -> String {
  if let s = attr(el, name) as? String { return s }
  if let n = attr(el, name) as? NSNumber { return n.stringValue }
  return ""
}
func children(_ el: AXUIElement) -> [AXUIElement] { (attr(el, kAXChildrenAttribute) as? [AXUIElement]) ?? [] }
func label(_ el: AXUIElement) -> String {
  for a in [kAXTitleAttribute, kAXDescriptionAttribute, "AXPlaceholderValue", kAXHelpAttribute] {
    let s = str(el, a)
    if !s.isEmpty { return s }
  }
  return ""
}

let actionable: Set<String> = ["AXButton", "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXMenuButton", "AXTextField", "AXTextArea",
                               "AXSearchField", "AXComboBox", "AXLink", "AXSlider", "AXDisclosureTriangle", "AXTab", "AXMenuItem", "AXSwitch"]

let args = CommandLine.arguments
guard args.count >= 2 else { fail("usage: jarvis-ax trusted|tree|press|set|menu …") }

if args[1] == "trusted" {
  let opts = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: args.contains("--prompt")] as CFDictionary
  emit(["ok": true, "trusted": AXIsProcessTrustedWithOptions(opts)])
  exit(0)
}
guard AXIsProcessTrusted() else {
  fail("Accessibility permission is not granted", ["needsPermission": true])
}
guard args.count >= 3 else { fail("missing app name") }
let appName = args[2]

// App names can carry invisible characters (WhatsApp calls itself "\u{200E}WhatsApp"); compare without them, and prefer real
// apps over helpers such as "AutoFill (WhatsApp)". A bundle id ("net.whatsapp.WhatsApp") also works.
func plain(_ s: String) -> String {
  s.unicodeScalars.filter { !(0x200B...0x200F).contains($0.value) && !(0x202A...0x202E).contains($0.value) && $0.value != 0xFEFF }
    .map(String.init).joined().trimmingCharacters(in: .whitespaces).lowercased()
}
let want = plain(appName)
let matches = NSWorkspace.shared.runningApplications.filter { plain($0.localizedName ?? "") == want || ($0.bundleIdentifier ?? "").lowercased() == want }
guard let app = matches.first(where: { $0.activationPolicy == .regular }) ?? matches.first else {
  fail("\(appName) is not running")
}
let appEl = AXUIElementCreateApplication(app.processIdentifier)
// Electron apps (Claude, VS Code, Slack…) only build their accessibility tree when asked to.
AXUIElementSetAttributeValue(appEl, "AXManualAccessibility" as CFString, kCFBooleanTrue)

func isFront() -> Bool { NSWorkspace.shared.frontmostApplication?.processIdentifier == app.processIdentifier }
func focusedElement() -> AXUIElement? {
  guard let f = attr(appEl, kAXFocusedUIElementAttribute) else { return nil }
  return (f as! AXUIElement)
}
func focusedInfo() -> [String: Any] {
  guard let f = focusedElement() else { return ["focusedRole": "", "focusedValue": NSNull()] }
  let v = attr(f, kAXValueAttribute) as? String
  return ["focusedRole": str(f, kAXRoleAttribute).replacingOccurrences(of: "AX", with: ""), "focusedLabel": String(label(f).prefix(80)),
          "focusedValue": v.map { String($0.suffix(500)) } ?? NSNull()]
}

// Keystrokes go to this app's process only (postToPid), and only while it is the frontmost app, so a focus change can never
// send typing somewhere else. Each call re-checks before every chunk.
let keyCodes: [String: CGKeyCode] = ["return": 36, "enter": 36, "tab": 48, "space": 49, "delete": 51, "escape": 53, "esc": 53,
                                     "left": 123, "right": 124, "down": 125, "up": 126, "a": 0, "f": 3, "k": 40, "l": 37, "n": 45, "v": 9, "t": 17]
func requireFront() {
  if NSWorkspace.shared.frontmostApplication?.bundleIdentifier == "com.apple.loginwindow" { fail("the Mac is locked; nothing was typed") }
  if !isFront() { fail("\(appName) is not the frontmost app (\(NSWorkspace.shared.frontmostApplication?.localizedName ?? "?") is); nothing was typed") }
}
func post(_ code: CGKeyCode, flags: CGEventFlags = [], unicode: [UniChar]? = nil) {
  let src = CGEventSource(stateID: .hidSystemState)
  for down in [true, false] {
    guard let e = CGEvent(keyboardEventSource: src, virtualKey: code, keyDown: down) else { continue }
    e.flags = flags
    if let u = unicode { e.keyboardSetUnicodeString(stringLength: u.count, unicodeString: u) }
    e.postToPid(app.processIdentifier)
  }
  usleep(12_000)
}

func frontWindow() -> AXUIElement? {
  if let w = attr(appEl, kAXFocusedWindowAttribute) { return (w as! AXUIElement) }
  if let w = attr(appEl, kAXMainWindowAttribute) { return (w as! AXUIElement) }
  return (attr(appEl, kAXWindowsAttribute) as? [AXUIElement])?.first
}

// Depth-first walk of the front window. Ids are child-index paths ("0.3.1"), stable while the window doesn't change.
struct Found { let id: String; let el: AXUIElement; let role: String; let title: String }
func walk(_ root: AXUIElement, limit: Int = 400) -> [Found] {
  var out: [Found] = []
  var visited = 0
  func go(_ el: AXUIElement, _ path: String, _ depth: Int) {
    visited += 1
    if visited > 4000 || out.count >= limit || depth > 14 { return }
    let role = str(el, kAXRoleAttribute)
    if actionable.contains(role) { out.append(Found(id: path, el: el, role: role, title: label(el))) }
    for (i, c) in children(el).enumerated() { go(c, path.isEmpty ? "\(i)" : "\(path).\(i)", depth + 1) }
  }
  go(root, "", 0)
  return out
}
// Text the window shows (labels, a calculator's display, an error message), so the effect of a press can be read back.
func visibleText(_ root: AXUIElement, limit: Int = 40) -> [String] {
  var out: [String] = []
  var visited = 0
  func go(_ el: AXUIElement, _ depth: Int) {
    visited += 1
    if visited > 4000 || out.count >= limit || depth > 14 { return }
    if str(el, kAXRoleAttribute) == "AXStaticText" {
      let v = str(el, kAXValueAttribute).isEmpty ? label(el) : str(el, kAXValueAttribute)
      let t = v.trimmingCharacters(in: .whitespacesAndNewlines)
      if !t.isEmpty { out.append(String(t.prefix(120))) }
    }
    for c in children(el) { go(c, depth + 1) }
  }
  go(root, 0)
  return out
}

// "@0.3.1" is an id from `tree`; anything else is a visible name ("2" means the button labelled 2, never child number 2).
func element(_ target: String, in items: [Found]) -> Found? {
  if target.hasPrefix("@") { return items.first { "@" + $0.id == target } }
  let t = target.lowercased()
  return items.first { $0.title.lowercased() == t } ?? items.first { !$0.title.isEmpty && $0.title.lowercased().contains(t) }
}

let cmd = args[1]
switch cmd {
case "tree":
  guard let w = frontWindow() else { fail("\(appName) has no open window") }
  let items = walk(w).map { f -> [String: Any] in
    var d: [String: Any] = ["id": "@" + f.id, "role": f.role.replacingOccurrences(of: "AX", with: ""), "title": String(f.title.prefix(80))]
    let v = str(f.el, kAXValueAttribute)
    if !v.isEmpty { d["value"] = String(v.prefix(60)) }
    if let e = attr(f.el, kAXEnabledAttribute) as? Bool, !e { d["enabled"] = false }
    return d
  }
  emit(["ok": true, "app": app.localizedName ?? appName, "window": str(w, kAXTitleAttribute), "elements": items, "texts": visibleText(w)])

case "press", "set":
  guard args.count >= 4, let w = frontWindow() else { fail("missing target, or \(appName) has no open window") }
  guard let f = element(args[3], in: walk(w, limit: 2000)) else { fail("no control matching “\(args[3])” in \(appName)'s front window") }
  let before = str(w, kAXTitleAttribute)
  if cmd == "press" {
    let valueBefore = str(f.el, kAXValueAttribute)
    let r = AXUIElementPerformAction(f.el, kAXPressAction as CFString)
    guard r == .success else { fail("\(appName) refused to press “\(f.title)” (AXError \(r.rawValue))") }
    Thread.sleep(forTimeInterval: 0.6)
    let after = frontWindow().map { str($0, kAXTitleAttribute) } ?? ""
    emit(["ok": true, "pressed": f.title, "role": f.role, "windowBefore": before, "windowAfter": after,
          "valueBefore": valueBefore, "valueAfter": str(f.el, kAXValueAttribute)])
  } else {
    guard args.count >= 5 else { fail("missing text") }
    let r = AXUIElementSetAttributeValue(f.el, kAXValueAttribute as CFString, args[4] as CFString)
    guard r == .success else { fail("\(appName) did not accept text in “\(f.title)” (AXError \(r.rawValue))") }
    emit(["ok": true, "field": f.title, "readBack": str(f.el, kAXValueAttribute)])
  }

case "menu":
  guard args.count >= 4 else { fail("missing menu path") }
  guard let bar = attr(appEl, kAXMenuBarAttribute) else { fail("\(appName) has no menu bar") }
  var level: [AXUIElement] = children(bar as! AXUIElement)
  var picked: AXUIElement?
  for (n, name) in args[3...].enumerated() {
    guard let item = level.first(where: { str($0, kAXTitleAttribute).lowercased() == name.lowercased() })
      ?? level.first(where: { str($0, kAXTitleAttribute).lowercased().hasPrefix(name.lowercased()) }) else {
      let options = level.map { str($0, kAXTitleAttribute) }.filter { !$0.isEmpty }
      fail("no menu item “\(name)”", ["options": Array(options.prefix(40))])
    }
    picked = item
    if n < args.count - 4 { level = children(item).flatMap { children($0) } }  // item -> its AXMenu -> the menu's items
  }
  if let e = attr(picked!, kAXEnabledAttribute) as? Bool, !e { fail("that menu item is disabled right now") }
  let r = AXUIElementPerformAction(picked!, kAXPressAction as CFString)
  guard r == .success else { fail("\(appName) refused the menu item (AXError \(r.rawValue))") }
  emit(["ok": true, "chosen": args[3...].joined(separator: " > ")])

case "activate":
  app.activate()  // only the app's key window: bringing every window forward can put a panel over the document
  for _ in 0..<30 where !isFront() { usleep(100_000) }
  emit(["ok": isFront(), "frontmost": isFront(), "error": isFront() ? "" : "\(appName) did not come to the front"])

case "focused":
  emit(["ok": true, "frontmost": isFront()].merging(focusedInfo()) { a, _ in a })

case "typetext":
  guard args.count >= 4 else { fail("missing text") }
  requireFront()
  let units = Array(args[3].utf16)
  var i = 0
  while i < units.count {
    requireFront()
    let n = 1  // one character per key event: many apps ignore multi-character events
    post(0, unicode: Array(units[i..<(i + n)]))
    i += n
  }
  usleep(250_000)
  emit(["ok": true, "typed": units.count].merging(focusedInfo()) { a, _ in a })

case "key":
  guard args.count >= 4 else { fail("missing key, e.g. return or cmd+n") }
  requireFront()
  var flags: CGEventFlags = []
  let parts = args[3].lowercased().split(separator: "+").map(String.init)
  for m in parts.dropLast() {
    switch m {
    case "cmd", "command": flags.insert(.maskCommand)
    case "shift": flags.insert(.maskShift)
    case "alt", "option", "opt": flags.insert(.maskAlternate)
    case "ctrl", "control": flags.insert(.maskControl)
    default: fail("unknown modifier \(m)")
    }
  }
  guard let last = parts.last, let code = keyCodes[last] else { fail("unknown key \(args[3])") }
  post(code, flags: flags)
  usleep(300_000)
  emit(["ok": true, "pressed": args[3]].merging(focusedInfo()) { a, _ in a })

default:
  fail("unknown command \(cmd)")
}
