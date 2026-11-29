// Host app: `VaeloFPSpike` registers the "Vaelo" File Provider domain (if missing), `remove` removes it, `reimport` makes macOS
// forget what it cached and list the whole drive again (use after the engine's data changed in ways the anchor did not announce).
import FileProvider
import Foundation
let domain = NSFileProviderDomain(identifier: NSFileProviderDomainIdentifier("spike"), displayName: "Vaelo")
let done = DispatchSemaphore(value: 0)
if CommandLine.arguments.contains("remove") {
    NSFileProviderManager.removeAllDomains { err in print("removeAllDomains:", err.map { "\($0)" } ?? "ok"); done.signal() }
} else if CommandLine.arguments.contains("reimport") {
    guard let m = NSFileProviderManager(for: domain) else { print("no manager"); exit(1) }
    m.reimportItems(below: .rootContainer) { err in print("reimport:", err.map { "\($0)" } ?? "ok"); done.signal() }
} else {
    NSFileProviderManager.add(domain) { err in print("add domain:", err.map { "\($0)" } ?? "ok"); done.signal() }
}
_ = done.wait(timeout: .now() + 20)
