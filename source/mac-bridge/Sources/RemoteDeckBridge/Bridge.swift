// RemoteDeck Bridge — Bluetooth-Brücke zwischen iPhone und Anki
// Copyright (C) 2026 Lukas Gatzen
//
// Freie Software unter der GNU Affero General Public License, Fassung 3 oder
// später. Es gibt keine Gewährleistung. Der Lizenztext liegt als LICENSE bei
// und unter <https://www.gnu.org/licenses/>.

import Foundation
import CoreBluetooth

/// Reicht Befehle vom iPhone per Bluetooth an Anki weiter.
///
/// ## Warum es dieses Programm überhaupt gibt
/// Bluetooth aus dem Anki-Add-on heraus ist unmöglich: macOS beendet jeden
/// Prozess hart, der ohne hinterlegte Begründung darauf zugreift, und Ankis
/// Programmdatei enthält keine. Ein Zugriff aus dem Add-on würde Anki also
/// abstürzen lassen. Diese Brücke bringt die Begründung mit und ist damit der
/// einzig gangbare Weg.
///
/// ## Was sie tut
/// Sie bietet sich dem iPhone per Bluetooth an und leitet alles Empfangene an
/// Anki weiter — über `127.0.0.1`. Das ist der eigentliche Kniff: Auf diesem
/// Weg gibt es kein WLAN, keine Firewall-Nachfrage und keine abgeschotteten
/// Uni-Netze. Die Strecke, an der bisher alles scheiterte, entfällt komplett.
///
/// Die Brücke prüft nichts und entschlüsselt nichts. Ob eine Anfrage erlaubt
/// ist, entscheidet weiterhin das Add-on anhand des Schlüssels — ein fremdes
/// Telefon in Bluetooth-Reichweite kommt also nicht weiter als bis hierher.
final class Bridge: NSObject {

    private var peripheral: CBPeripheralManager?
    private var responseCharacteristic: CBMutableCharacteristic?
    private let incoming = Wire.Reassembler()

    /// Wohin die Befehle weitergereicht werden — aus der Add-on-Konfiguration.
    private var ankiPort: Int = 8766

    /// Wird bei jeder Zustandsänderung gerufen, damit das Menü sie anzeigt.
    var onStatusChange: ((Status) -> Void)?

    enum Status: Equatable {
        case bluetoothOff
        case unauthorized
        case advertising
        case connected(String)

        var text: String {
            switch self {
            case .bluetoothOff:      return "Bluetooth ist aus"
            case .unauthorized:      return "Bluetooth nicht erlaubt"
            case .advertising:       return "Bereit — warte aufs iPhone"
            case .connected(let n):  return "Verbunden mit \(n)"
            }
        }
    }

    private(set) var status: Status = .bluetoothOff {
        didSet {
            guard status != oldValue else { return }
            onStatusChange?(status)
            writeStatusFile()
        }
    }

    /// Schreibt den Zustand in eine Datei.
    ///
    /// Ein Menüleisten-Symbol lässt sich nicht aus der Ferne ablesen. Bei
    /// einem Programm ohne Fenster ist das die einzige Möglichkeit, bei einer
    /// Support-Anfrage zu erfahren, was es gerade tut.
    private func writeStatusFile() {
        let directory = FileManager.default
            .homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/RemoteDeckBridge",
                                    isDirectory: true)
        try? FileManager.default.createDirectory(at: directory,
                                                 withIntermediateDirectories: true)

        let stamp = ISO8601DateFormatter().string(from: Date())
        let text = "\(stamp)\n\(status.text)\nAnki-Port: \(ankiPort)\n"
        try? text.write(to: directory.appendingPathComponent("status.txt"),
                        atomically: true, encoding: .utf8)
    }

    func start() {
        readAddonConfig()
        peripheral = CBPeripheralManager(delegate: self, queue: nil)
    }

    // MARK: - Add-on-Konfiguration

    /// Liest Port aus der Konfiguration, die das Add-on selbst anlegt.
    ///
    /// Bewusst so herum: Der Nutzer soll hier nichts eintragen müssen. Was das
    /// Add-on beim ersten Start festgelegt hat, gilt auch für die Brücke.
    private func readAddonConfig() {
        let path = ("~/Library/Application Support/Anki2/addons21/"
                    + "remotedeck_connect/user_files/config.json") as NSString
        let url = URL(fileURLWithPath: path.expandingTildeInPath)

        guard let data = try? Data(contentsOf: url),
              let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return }

        if let port = json["port"] as? Int { ankiPort = port }
    }

    // MARK: - Weiterleitung an Anki

    /// Schickt die Anfrage unverändert an Anki und liefert dessen Antwort.
    private func forward(_ payload: Data) async -> Data {
        guard let url = URL(string: "http://127.0.0.1:\(ankiPort)") else {
            return errorPayload("Ungültiger Port")
        }

        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = payload
        request.timeoutInterval = 12

        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            // Der Schlüssel wird vom Add-on geprüft; wir reichen dessen Urteil
            // unverändert weiter, damit die App dieselben Meldungen sieht wie
            // über WLAN.
            if let http = response as? HTTPURLResponse, http.statusCode == 403 {
                return data.isEmpty ? errorPayload("Falscher Schlüssel") : data
            }
            return data
        } catch {
            return errorPayload("Anki antwortet nicht. Läuft es gerade?")
        }
    }

    private func errorPayload(_ message: String) -> Data {
        (try? JSONSerialization.data(withJSONObject: ["result": NSNull(),
                                                      "error": message]))
            ?? Data(#"{"result":null,"error":"Fehler"}"#.utf8)
    }

    // MARK: - Antworten stückeln

    /// Schickt die Antwort in Bluetooth-tauglichen Häppchen zurück.
    private func send(_ payload: Data, to central: CBCentral) {
        guard let characteristic = responseCharacteristic,
              let manager = peripheral else { return }

        let framed = Wire.frame(payload)
        let limit = max(20, central.maximumUpdateValueLength)
        var offset = 0

        while offset < framed.count {
            let end = min(offset + limit, framed.count)
            let chunk = framed.subdata(in: offset..<end)
            // Nimmt die Warteschlange kein Paket mehr an, wird der Rest im
            // Rückruf `IsReadyToUpdateSubscribers` nachgereicht.
            if manager.updateValue(chunk, for: characteristic,
                                   onSubscribedCentrals: [central]) {
                offset = end
            } else {
                pending = framed.subdata(in: offset..<framed.count)
                pendingCentral = central
                return
            }
        }
    }

    private var pending: Data?
    private var pendingCentral: CBCentral?
}

// MARK: - CoreBluetooth

extension Bridge: CBPeripheralManagerDelegate {

    func peripheralManagerDidUpdateState(_ manager: CBPeripheralManager) {
        switch manager.state {
        case .poweredOn:
            publishService(on: manager)
        case .unauthorized:
            status = .unauthorized
        default:
            status = .bluetoothOff
        }
    }

    private func publishService(on manager: CBPeripheralManager) {
        let request = CBMutableCharacteristic(
            type: Wire.requestUUID,
            properties: [.write, .writeWithoutResponse],
            value: nil,
            permissions: [.writeable])

        let response = CBMutableCharacteristic(
            type: Wire.responseUUID,
            properties: [.notify],
            value: nil,
            permissions: [.readable])
        responseCharacteristic = response

        let service = CBMutableService(type: Wire.serviceUUID, primary: true)
        service.characteristics = [request, response]

        manager.removeAllServices()
        manager.add(service)
    }

    func peripheralManager(_ manager: CBPeripheralManager,
                           didAdd service: CBService, error: Error?) {
        guard error == nil else {
            status = .bluetoothOff
            return
        }
        // Der Rechnername steht in der Anzeige des iPhones, damit man bei
        // mehreren Rechnern den richtigen erkennt.
        manager.startAdvertising([
            CBAdvertisementDataServiceUUIDsKey: [Wire.serviceUUID],
            CBAdvertisementDataLocalNameKey: Host.current().localizedName ?? "Mac",
        ])
    }

    func peripheralManagerDidStartAdvertising(_ manager: CBPeripheralManager,
                                              error: Error?) {
        status = error == nil ? .advertising : .bluetoothOff
    }

    func peripheralManager(_ manager: CBPeripheralManager, central: CBCentral,
                           didSubscribeTo characteristic: CBCharacteristic) {
        incoming.reset()
        status = .connected("iPhone")
    }

    func peripheralManager(_ manager: CBPeripheralManager, central: CBCentral,
                           didUnsubscribeFrom characteristic: CBCharacteristic) {
        incoming.reset()
        status = .advertising
    }

    func peripheralManager(_ manager: CBPeripheralManager,
                           didReceiveWrite requests: [CBATTRequest]) {
        for request in requests {
            guard let value = request.value else { continue }
            for message in incoming.feed(value) {
                let central = request.central
                Task { [weak self] in
                    guard let self else { return }
                    let answer = await self.forward(message)
                    self.send(answer, to: central)
                }
            }
        }
        if let first = requests.first {
            manager.respond(to: first, withResult: .success)
        }
    }

    func peripheralManagerIsReady(toUpdateSubscribers manager: CBPeripheralManager) {
        guard let rest = pending, let central = pendingCentral,
              let characteristic = responseCharacteristic else { return }

        var offset = 0
        let limit = max(20, central.maximumUpdateValueLength)
        while offset < rest.count {
            let end = min(offset + limit, rest.count)
            if manager.updateValue(rest.subdata(in: offset..<end),
                                   for: characteristic,
                                   onSubscribedCentrals: [central]) {
                offset = end
            } else {
                pending = rest.subdata(in: offset..<rest.count)
                return
            }
        }
        pending = nil
        pendingCentral = nil
    }
}
