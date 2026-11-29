// vaelo-fp-host: the small helper inside the app that registers the native Finder drive with macOS.
//   vaelo-fp-host add     <domain-id> <display-name>   register the drive (no-op if it exists)
//   vaelo-fp-host remove  <domain-id>                  remove it
//   vaelo-fp-host reimport <domain-id>                 make macOS list the whole drive again
//   vaelo-fp-host status  [<domain-id>]                one JSON line: every registered domain, whether the user switched it on, its folder
// Prints ONE JSON line on stdout. It must run from inside the app bundle that carries the extension (the app starts it).
import FileProvider
import Foundation

func emit(_ o: [String: Any]) {
    let d = try! JSONSerialization.data(withJSONObject: o, options: [.sortedKeys])
    print(String(decoding: d, as: UTF8.self))
}

let args = CommandLine.arguments
let cmd = args.count > 1 ? args[1] : "status"
let did = args.count > 2 ? args[2] : ""
let name = args.count > 3 ? args[3] : "Vaelo"
let done = DispatchSemaphore(value: 0)

func finish(_ ok: Bool, _ err: Error?) { emit(["ok": ok && err == nil, "error": err.map { "\($0)" } ?? ""]); done.signal() }

switch cmd {
case "add":
    NSFileProviderManager.getDomainsWithCompletionHandler { domains, _ in
        if domains.contains(where: { $0.identifier.rawValue == did }) { finish(true, nil); return }
        NSFileProviderManager.add(NSFileProviderDomain(identifier: NSFileProviderDomainIdentifier(did), displayName: name)) { finish(true, $0) }
    }
case "remove":
    NSFileProviderManager.getDomainsWithCompletionHandler { domains, _ in
        guard let d = domains.first(where: { $0.identifier.rawValue == did }) else { finish(true, nil); return }
        NSFileProviderManager.remove(d) { finish(true, $0) }
    }
case "reimport":
    NSFileProviderManager.getDomainsWithCompletionHandler { domains, _ in
        guard let d = domains.first(where: { $0.identifier.rawValue == did }), let m = NSFileProviderManager(for: d) else { finish(false, nil); return }
        m.reimportItems(below: .rootContainer) { finish(true, $0) }
    }
default:
    NSFileProviderManager.getDomainsWithCompletionHandler { domains, err in
        var out: [[String: Any]] = []
        let group = DispatchGroup()
        for d in domains where did.isEmpty || d.identifier.rawValue == did {
            var row: [String: Any] = ["id": d.identifier.rawValue, "name": d.displayName, "enabled": d.userEnabled]
            group.enter()
            if let m = NSFileProviderManager(for: d) {
                m.getUserVisibleURL(for: .rootContainer) { url, _ in row["path"] = url?.path ?? ""; out.append(row); group.leave() }
            } else { out.append(row); group.leave() }
        }
        group.notify(queue: .global()) { emit(["ok": err == nil, "domains": out]); done.signal() }
    }
}
_ = done.wait(timeout: .now() + 20)
