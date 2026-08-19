// RemoteDeck Bridge — Bluetooth-Brücke zwischen iPhone und Anki
// Copyright (C) 2026 Lukas Gatzen
//
// Freie Software unter der GNU Affero General Public License, Fassung 3 oder
// später. Es gibt keine Gewährleistung. Der Lizenztext liegt als LICENSE bei
// und unter <https://www.gnu.org/licenses/>.

import AppKit

/// RemoteDeck Bridge — sitzt in der Menüleiste und verbindet Anki per
/// Bluetooth mit dem iPhone.
///
/// Bewusst ein Programm ohne Fenster: Es hat genau eine Aufgabe und soll nicht
/// im Weg stehen. Das Symbol in der Menüleiste zeigt den Zustand; mehr braucht
/// es im Alltag nicht.
final class AppDelegate: NSObject, NSApplicationDelegate {

    private var statusItem: NSStatusItem?
    private let bridge = Bridge()

    func applicationDidFinishLaunching(_ notification: Notification) {
        setUpMenu()
        followAnki()

        bridge.onStatusChange = { [weak self] status in
            DispatchQueue.main.async { self?.render(status) }
        }
        bridge.start()
        render(bridge.status)
    }

    /// Anki-Bündelkennung. Das Programm heißt nach außen „Anki“, meldet sich
    /// aber als Starter — der eigentliche Anki-Prozess läuft darin.
    private static let ankiBundleID = "net.ankiweb.launcher"

    /// Beendet sich mit Anki.
    ///
    /// Ohne Anki hat die Brücke nichts weiterzureichen; sie dann noch in der
    /// Menüleiste stehen zu lassen, wäre nur ein Programm, das man von Hand
    /// wegräumen muss. Läuft Anki beim Start gar nicht, bleibt die Brücke
    /// trotzdem stehen — sonst wäre sie sofort wieder weg, wenn jemand sie
    /// vor Anki öffnet.
    private func followAnki() {
        NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didTerminateApplicationNotification,
            object: nil, queue: .main
        ) { note in
            let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication
            guard app?.bundleIdentifier == Self.ankiBundleID else { return }
            NSApp.terminate(nil)
        }
    }

    private func setUpMenu() {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        item.button?.image = NSImage(systemSymbolName: "rectangle.on.rectangle.angled",
                                     accessibilityDescription: "RemoteDeck")

        let menu = NSMenu()
        menu.addItem(NSMenuItem(title: "RemoteDeck Bridge", action: nil, keyEquivalent: ""))
        menu.addItem(.separator())
        menu.addItem(NSMenuItem(title: "Zustand wird geprüft …", action: nil, keyEquivalent: ""))
        menu.addItem(.separator())
        // Jeder Eintrag bekommt sein Ziel direkt beim Anlegen, nie über einen
        // Rundruf an alle und nie über die Suche nach seinem Titel. Beides
        // ging hier schon schief: Ein pauschales Ziel für alle Einträge ließ
        // „Beenden“ ins Leere zeigen, woraufhin macOS es stumm ausgraute. Eine
        // Suche nach dem Titel wäre derselbe Fehler in Grün — ein Tippfehler
        // im Text, und der Eintrag ist wieder tot, ohne dass es auffällt.
        let helpItem = NSMenuItem(title: "Hilfe im Netz …",
                                  action: #selector(openHelp), keyEquivalent: "")
        helpItem.target = self
        menu.addItem(helpItem)

        // `terminate(_:)` gehört NSApplication — dort muss das Ziel hinzeigen.
        let quitItem = NSMenuItem(title: "Beenden",
                                  action: #selector(NSApplication.terminate(_:)),
                                  keyEquivalent: "q")
        quitItem.target = NSApp
        menu.addItem(quitItem)

        item.menu = menu
        statusItem = item
    }

    /// Der Zustand steht als Menüeintrag, nicht als Fenster — man schaut nur
    /// hin, wenn etwas klemmt.
    private func render(_ status: Bridge.Status) {
        statusItem?.menu?.item(at: 2)?.title = status.text

        let symbol: String
        switch status {
        case .connected:    symbol = "rectangle.on.rectangle.angled.fill"
        case .advertising:  symbol = "rectangle.on.rectangle.angled"
        default:            symbol = "exclamationmark.triangle"
        }
        statusItem?.button?.image = NSImage(systemSymbolName: symbol,
                                            accessibilityDescription: status.text)
    }

    @objc private func openHelp() {
        guard let url = URL(string: "https://misterlg.github.io/remotedeck-legal/support.html")
        else { return }
        NSWorkspace.shared.open(url)
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
// Kein Dock-Symbol: Das Programm lebt in der Menüleiste.
app.setActivationPolicy(.accessory)
app.run()
