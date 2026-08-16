// RemoteDeck Bridge — Bluetooth-Brücke zwischen iPhone und Anki
// Copyright (C) 2026 Lukas Gatzen
//
// Freie Software unter der GNU Affero General Public License, Fassung 3 oder
// später. Es gibt keine Gewährleistung. Der Lizenztext liegt als LICENSE bei
// und unter <https://www.gnu.org/licenses/>.

import Foundation
import CoreBluetooth

/// Gemeinsame Kennungen und Rahmenformat für die Bluetooth-Strecke.
///
/// Muss auf beiden Seiten identisch sein — die iPhone-Seite hat eine
/// wortgleiche Entsprechung.
enum Wire {

    /// Der Dienst, unter dem sich die Brücke anbietet.
    static let serviceUUID = CBUUID(string: "A5F0D100-6C7B-4B3E-9A1D-2E4F8C7B1A01")
    /// Das iPhone schreibt hierhin seine Anfragen.
    static let requestUUID = CBUUID(string: "A5F0D101-6C7B-4B3E-9A1D-2E4F8C7B1A01")
    /// Die Brücke schickt hierüber ihre Antworten zurück.
    static let responseUUID = CBUUID(string: "A5F0D102-6C7B-4B3E-9A1D-2E4F8C7B1A01")

    /// Zerlegt Daten in übertragbare Stücke.
    ///
    /// Bluetooth trägt je Paket nur gut 180 Byte; eine Deckliste ist ein
    /// Vielfaches davon. Jede Nachricht beginnt deshalb mit ihrer Gesamtlänge,
    /// und die Gegenseite sammelt so lange, bis sie vollständig ist.
    ///
    /// Aufbau: `[4 Byte Gesamtlänge][Nutzdaten …]`
    static func frame(_ payload: Data) -> Data {
        var out = Data()
        var length = UInt32(payload.count).bigEndian
        withUnsafeBytes(of: &length) { out.append(contentsOf: $0) }
        out.append(payload)
        return out
    }

    /// Setzt eintreffende Stücke wieder zu ganzen Nachrichten zusammen.
    ///
    /// Bewusst als Klasse mit Zustand: Die Stücke treffen über mehrere
    /// Rückrufe verteilt ein, und zwischen zwei Nachrichten darf nichts
    /// verloren gehen oder durcheinandergeraten.
    final class Reassembler {
        private var buffer = Data()

        /// Nimmt ein Stück entgegen und liefert jede darin vollständig
        /// gewordene Nachricht.
        func feed(_ chunk: Data) -> [Data] {
            buffer.append(chunk)
            var messages: [Data] = []

            while buffer.count >= 4 {
                let length = buffer.prefix(4).withUnsafeBytes {
                    UInt32(bigEndian: $0.loadUnaligned(as: UInt32.self))
                }
                let total = 4 + Int(length)
                guard buffer.count >= total else { break }
                messages.append(buffer.subdata(in: 4..<total))
                buffer.removeSubrange(0..<total)
            }
            return messages
        }

        func reset() { buffer.removeAll() }
    }
}
