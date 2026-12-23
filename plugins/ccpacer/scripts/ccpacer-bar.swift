// ccpacer menu bar app. Display only: everything it shows comes from
// `ccpacer.py meter --format json`, and every switch runs `ccpacer.py set ...`.
// Banners arrive as ccpacer://notify?title=...&body=... from the checker.
// Build: `python3 ccpacer.py app` (compiles this file with swiftc, no Xcode project).
import AppKit
import SwiftUI
import UserNotifications

let script = NSString(string: "~/.local/share/ccpacer/ccpacer.py").expandingTildeInPath

struct Usage: Decodable { let pct: Double; let left: String; let color: [Double]? }
func rgb(_ c: [Double]) -> Color { Color(red: c[0] / 255, green: c[1] / 255, blue: c[2] / 255) }
struct Codex: Decodable { let session: Usage?, week: Usage }
struct Choice: Decodable { let id: String; let label: String; let checked: Bool }
struct View_: Decodable {
    let title: String, state: String, color: [Double], message: String
    let preview: String?, stale: String?, hint: String?
    let session: Usage?, week: Usage
    let details: [String], notes: [String], modes: [Choice], mode: String, voices: [Choice], voice: String
    let preview_menu: Bool, pie: String, codex: Codex?
}

func run(_ args: [String]) -> Data? {
    let p = Process()
    p.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
    p.arguments = [script] + args
    let out = Pipe()
    p.standardOutput = out
    p.standardError = FileHandle.nullDevice
    do { try p.run() } catch { return nil }
    let data = out.fileHandleForReading.readDataToEndOfFile()
    p.waitUntilExit()
    return p.terminationStatus == 0 ? data : nil
}

func fetch() -> View_? {
    guard let data = run(["meter", "--format", "json"]) else { return nil }
    return try? JSONDecoder().decode(View_.self, from: data)
}

// Ten blocks, like the text bars it replaces.
struct Blocks: View {
    let pct: Double, fill: Color
    var body: some View {
        HStack(spacing: 2) {
            ForEach(0..<10, id: \.self) { i in
                RoundedRectangle(cornerRadius: 1.5)
                    .fill(Double(i) < (pct / 10).rounded(.down) ? fill : Color.secondary.opacity(0.25))
                    .frame(width: 9, height: 7)
            }
        }
    }
}

struct Row: View {
    let icon: String, usage: Usage?, fill: Color
    var body: some View {
        HStack(spacing: 8) {
            Image(systemName: icon).frame(width: 16)
            Blocks(pct: usage?.pct ?? 0, fill: fill)
            Text(usage.map { "\(Int($0.pct.rounded()))% \u{00b7} \($0.left)" } ?? "no session")
        }
        .font(.system(size: 13))
        .foregroundStyle(.secondary)
    }
}

struct Header: View {
    let v: View_
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if let p = v.preview { Text(p).font(.system(size: 11)).foregroundStyle(.secondary) }
            Text(v.message).font(.system(size: 14)).fixedSize(horizontal: false, vertical: true)
            Row(icon: "hourglass", usage: v.session, fill: v.session?.color.map(rgb) ?? .primary)
            Row(icon: "calendar", usage: v.week, fill: rgb(v.color))
            if let h = v.hint { Text(h).font(.system(size: 13)).foregroundStyle(.secondary) }
            if let c = v.codex {
                Text("Codex").font(.system(size: 11, weight: .semibold)).foregroundStyle(.secondary).padding(.top, 4)
                Row(icon: "hourglass", usage: c.session, fill: c.session?.color.map(rgb) ?? .primary)
                Row(icon: "calendar", usage: c.week, fill: c.week.color.map(rgb) ?? .primary)
            }
            ForEach([v.stale].compactMap { $0 }, id: \.self) {
                Text($0).font(.system(size: 11)).foregroundStyle(.secondary)
            }
        }
        .padding(.horizontal, 14).padding(.vertical, 6)
        .frame(width: 350, alignment: .leading)
    }
}

// Advanced details: key lines bright, the rest grey. A view, so rows don't highlight on hover.
struct Details: View {
    let main: [String], notes: [String]
    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            ForEach(main, id: \.self) { Text($0) }
            ForEach(notes, id: \.self) { Text($0).foregroundStyle(.secondary) }
        }
        .font(.system(size: 13))
        .padding(.horizontal, 14).padding(.vertical, 4)
        .fixedSize()
    }
}

final class Bar: NSObject, NSMenuDelegate, UNUserNotificationCenterDelegate {
    let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    let menu = NSMenu()
    var view: View_?

    override init() {
        super.init()
        menu.delegate = self
        item.menu = menu
        UNUserNotificationCenter.current().delegate = self
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert]) { _, _ in }
        NSAppleEventManager.shared().setEventHandler(
            self, andSelector: #selector(openURL(_:reply:)),
            forEventClass: AEEventClass(kInternetEventClass), andEventID: AEEventID(kAEGetURL))
        refresh()
        Timer.scheduledTimer(withTimeInterval: 10, repeats: true) { [weak self] _ in self?.refresh() }
    }

    @objc func openURL(_ event: NSAppleEventDescriptor, reply: NSAppleEventDescriptor) {
        guard let s = event.paramDescriptor(forKeyword: keyDirectObject)?.stringValue,
              let url = URLComponents(string: s), url.host == "notify" else { return }
        let q = Dictionary((url.queryItems ?? []).map { ($0.name, $0.value ?? "") }) { a, _ in a }
        let c = UNMutableNotificationContent()
        c.title = q["title"] ?? "ccpacer"
        c.body = q["body"] ?? ""
        UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: UUID().uuidString, content: c, trigger: nil))
        refresh()
    }

    // Show banners even while the menu is open.
    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                withCompletionHandler done: @escaping (UNNotificationPresentationOptions) -> Void) {
        done([.banner, .list])
    }

    func refresh() {
        view = fetch()
        guard let v = view, let button = item.button else {
            item.button?.title = "?"
            return
        }
        if let data = Data(base64Encoded: String(v.pie.split(separator: ",").last ?? "")),
           let img = NSImage(data: data) {
            img.size = NSSize(width: 18, height: 18)
            img.isTemplate = false
            button.image = img
            button.imagePosition = .imageLeft
        }
        button.title = " " + v.title
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        refresh()
        menu.removeAllItems()
        guard let v = view else {
            menu.addItem(withTitle: "No reading yet: it arrives with your next Claude Code reply.", action: nil, keyEquivalent: "")
            return
        }
        let header = NSMenuItem()
        let host = NSHostingView(rootView: Header(v: v))
        host.frame.size = host.fittingSize
        header.view = host
        menu.addItem(header)
        menu.addItem(.separator())

        let adv = NSMenu()
        let info = NSMenuItem()
        let infoView = NSHostingView(rootView: Details(main: v.details, notes: v.notes))
        infoView.frame.size = infoView.fittingSize
        info.view = infoView
        adv.addItem(info)
        adv.addItem(.separator())
        adv.addItem(choices("Frequency: \(v.mode)", v.modes, key: "mode"))
        adv.addItem(choices("Voice: \(v.voice)", v.voices, key: "voice"))
        if v.preview_menu {
            adv.addItem(.separator())
            adv.addItem(action("Show another wording", ["preview", "next"]))
            if v.preview != nil { adv.addItem(action("Back to live", ["preview", "off"])) }
        }
        let advItem = NSMenuItem(title: "Advanced", action: nil, keyEquivalent: "")
        advItem.submenu = adv
        menu.addItem(advItem)
        menu.addItem(.separator())
        menu.addItem(NSMenuItem(title: "Quit", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q"))
    }

    func choices(_ title: String, _ options: [Choice], key: String) -> NSMenuItem {
        let sub = NSMenu()
        for o in options {
            let i = action(o.label, ["set", key, o.id])
            i.state = o.checked ? .on : .off
            sub.addItem(i)
        }
        let i = NSMenuItem(title: title, action: nil, keyEquivalent: "")
        i.submenu = sub
        return i
    }

    func action(_ title: String, _ args: [String]) -> NSMenuItem {
        let i = NSMenuItem(title: title, action: #selector(runAction(_:)), keyEquivalent: "")
        i.target = self
        i.representedObject = args
        return i
    }

    @objc func runAction(_ sender: NSMenuItem) {
        if let args = sender.representedObject as? [String] { _ = run(args) }
        refresh()
    }
}

@main
enum App {
    static func main() {
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        let bar = Bar()
        withExtendedLifetime(bar) { app.run() }
    }
}
