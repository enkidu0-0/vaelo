// Vaelo native Finder drive: a File Provider extension that shows the drive's folders and files by asking the Python
// engine (the drive daemon) over a local socket.
// Built with plain swiftc (no Xcode): see build.sh.
import FileProvider
import Foundation
import UniformTypeIdentifiers

let appGroup = "group.app.vaelo.fpspike"
let readPiece = 4 * 1024 * 1024

/// Debug log in the extension's own temp folder (unified-log lines from a sandboxed extension are easy to lose).
func fplog(_ s: String) {
    let url = FileManager.default.temporaryDirectory.appendingPathComponent("vaelo-fp.log")
    let line = "\(Date()) \(s)\n"
    if let h = try? FileHandle(forWritingTo: url) { h.seekToEndOfFile(); h.write(Data(line.utf8)); try? h.close() }
    else { try? line.write(to: url, atomically: false, encoding: .utf8) }
}

// MARK: - talking to the engine

enum Remote {
    /// The engine's socket lives in the app's own support folder (the sandbox exception in ext.entitlements allows exactly that
    /// path). The extension's own home is its sandbox container, so ask the system for the REAL home folder.
    static func socketPath() -> String? {
        guard let pw = getpwuid(getuid()), let home = pw.pointee.pw_dir.map({ String(cString: $0) }) else { return nil }
        for folder in ["TGDrive-dev", "Vaelo"] {                      // dev build first, then the release app
            let p = "\(home)/Library/Application Support/\(folder)/fp.sock"
            if FileManager.default.fileExists(atPath: p) { return p }
        }
        return nil
    }

    /// One request/response over the Unix socket. Throws serverUnreachable when the drive daemon is not running.
    static func call(_ request: [String: Any], payload body: Data? = nil) throws -> (head: [String: Any], payload: Data) {
        guard let path = socketPath() else { fplog("no engine socket found"); throw NSFileProviderError(.serverUnreachable) }
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        if fd < 0 { throw NSFileProviderError(.serverUnreachable) }
        defer { close(fd) }
        var tv = timeval(tv_sec: 60, tv_usec: 0)
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
        var addr = sockaddr_un(); addr.sun_family = sa_family_t(AF_UNIX)
        let bytes = Array(path.utf8CString)
        if bytes.count > MemoryLayout.size(ofValue: addr.sun_path) { throw NSFileProviderError(.serverUnreachable) }
        withUnsafeMutableBytes(of: &addr.sun_path) { p in for (i, b) in bytes.enumerated() { p[i] = UInt8(bitPattern: b) } }
        let rc = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) }
        }
        if rc != 0 { fplog("connect to \(path) failed, errno \(errno)"); throw NSFileProviderError(.serverUnreachable) }
        var req = request
        if let b = body { req["bytes"] = b.count }
        var line = try JSONSerialization.data(withJSONObject: req); line.append(0x0A)
        if let b = body { line.append(b) }
        var sent = 0
        try line.withUnsafeBytes { raw in
            while sent < line.count {
                let n = write(fd, raw.baseAddress! + sent, line.count - sent)
                if n <= 0 { throw NSFileProviderError(.serverUnreachable) }
                sent += n
            }
        }
        var buf = Data(); var chunk = [UInt8](repeating: 0, count: 65536); var headEnd: Int? = nil
        while headEnd == nil {
            let n = read(fd, &chunk, chunk.count)
            if n <= 0 { throw NSFileProviderError(.serverUnreachable) }
            buf.append(chunk, count: n)
            headEnd = buf.firstIndex(of: 0x0A)
        }
        let he = headEnd!
        guard let head = try JSONSerialization.jsonObject(with: buf.subdata(in: 0..<he)) as? [String: Any] else {
            throw NSFileProviderError(.serverUnreachable)
        }
        var payload = buf.subdata(in: (he + 1)..<buf.count)
        let want = (head["bytes"] as? Int) ?? 0
        while payload.count < want {
            let n = read(fd, &chunk, chunk.count)
            if n <= 0 { throw NSFileProviderError(.serverUnreachable) }
            payload.append(chunk, count: n)
        }
        if (head["ok"] as? Bool) != true {
            switch head["error"] as? String {
            case "notfound": throw NSFileProviderError(.noSuchItem)
            case "unavailable": throw NSFileProviderError(.serverUnreachable)
            case "exists": throw NSFileProviderError(.filenameCollision)
            case "toobig": throw NSFileProviderError(.insufficientQuota)
            default: throw NSFileProviderError(.cannotSynchronize)
            }
        }
        return (head, payload)
    }
}

func nodeId(_ id: NSFileProviderItemIdentifier) -> Int? {
    if id == .rootContainer { return 1 }
    if id.rawValue.hasPrefix("n") { return Int(id.rawValue.dropFirst()) }
    return nil
}

func identifier(forNode n: Int) -> NSFileProviderItemIdentifier { n == 1 ? .rootContainer : NSFileProviderItemIdentifier("n\(n)") }

// MARK: - items

final class RemoteItem: NSObject, NSFileProviderItem, NSFileProviderItemDecorating {
    let json: [String: Any]
    init(_ j: [String: Any]) { json = j }
    var nid: Int { (json["id"] as? Int) ?? 0 }
    var isFolder: Bool { (json["dir"] as? Bool) ?? false }
    var itemIdentifier: NSFileProviderItemIdentifier { identifier(forNode: nid) }
    /// still on this Mac and not yet in Telegram -> the blue "uploading" badge (defined in the extension's Info.plist)
    var isStillUploading: Bool { ["staged", "uploading"].contains((json["state"] as? String) ?? "") }
    /// the engine gave up on this file for now (plain-words reason) -> the red "couldn't upload" badge instead of the blue one
    var uploadError: String? { json["upload_error"] as? String }
    var decorations: [NSFileProviderItemDecorationIdentifier]? {
        if uploadError != nil { return [NSFileProviderItemDecorationIdentifier(rawValue: "app.vaelo.fpspike.ext.failed")] }
        return isStillUploading ? [NSFileProviderItemDecorationIdentifier(rawValue: "app.vaelo.fpspike.ext.uploading")] : nil
    }
    var inTrash: Bool { (json["trashed"] as? Bool) ?? false }
    /// earlier versions are saved for this file -> Finder shows "Previous Versions…" (activation rule in the extension's Info.plist)
    var hasVersions: Bool { (json["versions"] as? Bool) ?? false }
    var userInfo: [AnyHashable: Any]? { ["hasVersions": hasVersions] }
    var parentItemIdentifier: NSFileProviderItemIdentifier {
        inTrash ? .trashContainer : identifier(forNode: (json["parent"] as? Int) ?? 1)
    }
    var filename: String { (json["name"] as? String) ?? "" }
    // stage 1: the tree can change (new folders, rename, move, delete); file CONTENTS are still read-only
    var capabilities: NSFileProviderItemCapabilities {
        isFolder ? [.allowsReading, .allowsContentEnumerating, .allowsAddingSubItems, .allowsRenaming, .allowsDeleting, .allowsReparenting, .allowsTrashing, .allowsEvicting]
                 : [.allowsReading, .allowsWriting, .allowsRenaming, .allowsDeleting, .allowsReparenting, .allowsTrashing, .allowsEvicting]
    }
    var contentType: UTType {
        if isFolder { return .folder }
        return UTType(filenameExtension: (filename as NSString).pathExtension) ?? .data
    }
    var documentSize: NSNumber? { isFolder ? nil : NSNumber(value: (json["size"] as? Int) ?? 0) }
    var contentModificationDate: Date? { (json["mtime"] as? Double).map { Date(timeIntervalSince1970: $0) } }
    var creationDate: Date? { contentModificationDate }
    var itemVersion: NSFileProviderItemVersion {
        NSFileProviderItemVersion(contentVersion: Data(((json["ver"] as? String) ?? "0").utf8),
                                  metadataVersion: Data("c2|\(json["mtime"] as? Double ?? 0)|\(filename)|\(json["state"] as? String ?? "")|\(uploadError == nil ? "" : "e")|\(hasVersions ? "v" : "")".utf8))
    }
}

// MARK: - Finder right-click actions (NSExtensionFileProviderActions in the Info.plist)

extension FileProviderExtension: NSFileProviderCustomAction {
    /// "Previous Versions…": the engine opens the Vaelo window on that file's versions. Nothing changes in the drive here.
    func performAction(identifier actionIdentifier: NSFileProviderExtensionActionIdentifier,
                       onItemsWithIdentifiers itemIdentifiers: [NSFileProviderItemIdentifier],
                       completionHandler: @escaping (Error?) -> Void) -> Progress {
        let progress = Progress(totalUnitCount: 1)
        guard actionIdentifier.rawValue == "app.vaelo.versions", let first = itemIdentifiers.first, let n = nodeId(first) else {
            completionHandler(NSError(domain: NSCocoaErrorDomain, code: NSFeatureUnsupportedError)); return progress
        }
        do {
            let r = try Remote.call(["op": "show_versions", "id": n])
            fplog("show_versions \(n): \(r.head)")
            completionHandler(nil)
        } catch {
            completionHandler(error)
        }
        progress.completedUnitCount = 1
        return progress
    }
}

let rootJSON: [String: Any] = ["id": 1, "parent": 1, "name": "Vaelo", "dir": true, "size": 0, "mtime": 0.0, "ver": "0"]

func stat(_ id: NSFileProviderItemIdentifier) throws -> RemoteItem {
    guard let n = nodeId(id) else { throw NSFileProviderError(.noSuchItem) }
    if n == 1 { return RemoteItem(rootJSON) }
    let r = try Remote.call(["op": "stat", "id": n])
    guard let item = r.head["item"] as? [String: Any] else { throw NSFileProviderError(.noSuchItem) }
    return RemoteItem(item)
}

func currentAnchor() -> String { ((try? Remote.call(["op": "anchor"]))?.head["anchor"] as? String) ?? "none" }

// MARK: - enumeration

final class Enumerator: NSObject, NSFileProviderEnumerator {
    let container: NSFileProviderItemIdentifier
    init(_ c: NSFileProviderItemIdentifier) { container = c }
    func invalidate() {}

    func enumerateItems(for observer: NSFileProviderEnumerationObserver, startingAt page: NSFileProviderPage) {
        if container == .workingSet {                    // macOS learns about items by listing folders; the working set only carries CHANGES
            observer.didEnumerate([]); observer.finishEnumerating(upTo: nil); return
        }
        fplog("enumerateItems for \(container.rawValue)")
        DispatchQueue.global().async {
            let isTrash = self.container == .trashContainer
            guard isTrash || nodeId(self.container) != nil else { observer.didEnumerate([]); observer.finishEnumerating(upTo: nil); return }
            do {
                let r = try Remote.call(isTrash ? ["op": "trash_list"] : ["op": "list", "id": nodeId(self.container)!])
                let items = (r.head["items"] as? [[String: Any]] ?? []).map { RemoteItem($0) }
                observer.didEnumerate(items)
                observer.finishEnumerating(upTo: nil)
            } catch { observer.finishEnumeratingWithError(error) }
        }
    }

    func enumerateChanges(for observer: NSFileProviderChangeObserver, from anchor: NSFileProviderSyncAnchor) {
        if container == .workingSet {                    // the change feed: exactly the items that changed since `anchor`
            DispatchQueue.global().async {
                let text = String(decoding: anchor.rawValue, as: UTF8.self)
                guard text.hasPrefix("ws:"), let since = Int(text.dropFirst(3)) else {
                    observer.finishEnumeratingWithError(NSFileProviderError(.syncAnchorExpired)); return
                }
                do {
                    let r = try Remote.call(["op": "changes", "since": since])
                    let items = (r.head["items"] as? [[String: Any]] ?? []).map { RemoteItem($0) }
                    let gone = (r.head["gone"] as? [Int] ?? []).map { identifier(forNode: $0) }
                    if !items.isEmpty { observer.didUpdate(items) }
                    if !gone.isEmpty { observer.didDeleteItems(withIdentifiers: gone) }
                    let seq = (r.head["seq"] as? Int) ?? since
                    observer.finishEnumeratingChanges(upTo: NSFileProviderSyncAnchor(Data("ws:\(seq)".utf8)),
                                                      moreComing: (r.head["more"] as? Bool) ?? false)
                } catch { observer.finishEnumeratingWithError(error) }
            }
            return
        }
        DispatchQueue.global().async {
            let now = currentAnchor()
            if String(decoding: anchor.rawValue, as: UTF8.self) == now {
                observer.finishEnumeratingChanges(upTo: anchor, moreComing: false)
            } else {
                observer.finishEnumeratingWithError(NSFileProviderError(.syncAnchorExpired))     // macOS re-lists from scratch
            }
        }
    }

    func currentSyncAnchor(completionHandler: @escaping (NSFileProviderSyncAnchor?) -> Void) {
        if container == .workingSet {
            DispatchQueue.global().async {
                let seq = ((try? Remote.call(["op": "seq"]))?.head["seq"] as? Int) ?? 0
                completionHandler(NSFileProviderSyncAnchor(Data("ws:\(seq)".utf8)))
            }
            return
        }
        DispatchQueue.global().async { completionHandler(NSFileProviderSyncAnchor(Data(currentAnchor().utf8))) }
    }
}

// MARK: - sending a file's bytes to the engine

/// Streams the file at `url` to the engine in 4 MiB pieces (it is collected in a side file and joins the drive in one atomic step),
/// then commits it as a new file (parent+name) or as the new content of an existing one (id).
func putFile(from url: URL?, target: [String: Any], progress: Progress) throws -> RemoteItem {
    var size = 0
    if let u = url { size = (try u.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0 }
    progress.totalUnitCount = Int64(max(size, 1))
    let token = (try Remote.call(["op": "put_begin"])).head["token"] as? String ?? ""
    if token.isEmpty { throw NSFileProviderError(.cannotSynchronize) }
    do {
        if let u = url, size > 0 {
            let fh = try FileHandle(forReadingFrom: u)
            defer { try? fh.close() }
            var off = 0
            while off < size {
                if progress.isCancelled { throw NSFileProviderError(.serverUnreachable) }
                guard let piece = try fh.read(upToCount: 4 * 1024 * 1024), !piece.isEmpty else { break }
                _ = try Remote.call(["op": "put_chunk", "token": token, "offset": off], payload: piece)
                off += piece.count
                progress.completedUnitCount = Int64(off)
            }
            if off != size { throw NSFileProviderError(.cannotSynchronize) }       // the source changed while we read it
        }
        var req = target; req["op"] = "put_commit"; req["token"] = token; req["size"] = size
        let r = try Remote.call(req)
        guard let j = r.head["item"] as? [String: Any] else { throw NSFileProviderError(.cannotSynchronize) }
        progress.completedUnitCount = progress.totalUnitCount
        return RemoteItem(j)
    } catch {
        _ = try? Remote.call(["op": "put_abort", "token": token])
        throw error
    }
}

// MARK: - freeing Mac space after upload

/// Files this extension handed to the engine that are not in Telegram yet. Once one is uploaded, its local copy is evicted (macOS keeps a
/// placeholder; opening the file downloads it again). Kept in the extension's own defaults so a restart does not forget them.
enum Evictions {
    private static let key = "vaelo.pendingEvict"
    private static let lock = NSLock()
    static func add(_ id: Int) { lock.lock(); var s = load(); s[String(id)] = 0; UserDefaults.standard.set(s, forKey: key); lock.unlock() }
    static func remove(_ id: Int) { lock.lock(); var s = load(); s[String(id)] = nil; UserDefaults.standard.set(s, forKey: key); lock.unlock() }
    static func failed(_ id: Int) -> Int {          // count failed attempts (file open in an app, etc.); give up after many
        lock.lock(); var s = load(); let n = (s[String(id)] ?? 0) + 1; s[String(id)] = n; UserDefaults.standard.set(s, forKey: key); lock.unlock(); return n
    }
    static func all() -> [Int] { lock.lock(); defer { lock.unlock() }; return load().keys.compactMap { Int($0) } }
    private static func load() -> [String: Int] { (UserDefaults.standard.dictionary(forKey: key) as? [String: Int]) ?? [:] }
}


// MARK: - the extension

@objc(FileProviderExtension)
final class FileProviderExtension: NSObject, NSFileProviderReplicatedExtension, NSFileProviderPartialContentFetching {
    let domain: NSFileProviderDomain
    private var watching = true

    required init(domain: NSFileProviderDomain) {
        self.domain = domain
        super.init()
        // tell macOS when the drive changed (the engine's anchor moved) so Finder refreshes by itself
        DispatchQueue.global(qos: .utility).async { [weak self] in
            var last = currentAnchor()
            var tick = 0
            while let me = self, me.watching {
                Thread.sleep(forTimeInterval: 2)
                tick += 1
                if tick % 3 == 0 { me.evictUploaded() }      // retry evictions (macOS needs a moment to learn the upload finished)
                let now = currentAnchor()
                if now != last && now != "none" {
                    last = now
                    NSFileProviderManager(for: me.domain)?.signalEnumerator(for: .workingSet) { _ in }
                }
            }
        }
    }

    func invalidate() { watching = false }

    /// For every file we handed over that is now safely in Telegram: drop the local copy (if the user wants that).
    func evictUploaded() {
        let pending = Evictions.all()
        if pending.isEmpty { return }
        guard let prefs = try? Remote.call(["op": "prefs"]) else { return }      // engine not reachable: try again later
        let wanted = (prefs.head["free_space_after_upload"] as? Bool) ?? true
        guard let manager = NSFileProviderManager(for: domain) else { return }
        for id in pending {
            let item: RemoteItem
            do { item = try stat(identifier(forNode: id)) }
            catch let e as NSFileProviderError where e.code == .noSuchItem { Evictions.remove(id); continue }   // deleted: forget it
            catch { continue }                                    // engine restarting / unreachable: keep it and try again later
            if item.isStillUploading { continue }
            if !wanted || item.isFolder { Evictions.remove(id); continue }
            manager.evictItem(identifier: item.itemIdentifier) { err in
                if let e = err as NSError?, e.code != NSFileProviderError.noSuchItem.rawValue {
                    let n = Evictions.failed(id)                // e.g. the file is open right now: try again on a later change
                    fplog("evict \(id) failed (\(n)): \(e.localizedDescription)")
                    if n >= 30 { Evictions.remove(id) }
                } else {
                    Evictions.remove(id); fplog("evicted \(id): local copy freed, the file stays in Telegram")
                }
            }
        }
    }

    func item(for identifier: NSFileProviderItemIdentifier, request: NSFileProviderRequest,
              completionHandler: @escaping (NSFileProviderItem?, Error?) -> Void) -> Progress {
        DispatchQueue.global().async {
            do { completionHandler(try stat(identifier), nil) } catch { completionHandler(nil, error) }
        }
        return Progress()
    }

    func enumerator(for containerItemIdentifier: NSFileProviderItemIdentifier, request: NSFileProviderRequest) throws -> NSFileProviderEnumerator {
        Enumerator(containerItemIdentifier)
    }

    // whole file: stream 4 MiB pieces into a temp file
    func fetchContents(for itemIdentifier: NSFileProviderItemIdentifier, version requestedVersion: NSFileProviderItemVersion?,
                       request: NSFileProviderRequest,
                       completionHandler: @escaping (URL?, NSFileProviderItem?, Error?) -> Void) -> Progress {
        let progress = Progress(totalUnitCount: 1)
        DispatchQueue.global().async {
            do {
                let item = try stat(itemIdentifier)
                let size = (item.json["size"] as? Int) ?? 0
                fplog("fetchContents (WHOLE file) \(item.filename) size=\(size)")
                progress.totalUnitCount = Int64(max(size, 1))
                let dir = (try? NSFileProviderManager(for: self.domain)?.temporaryDirectoryURL()) ?? FileManager.default.temporaryDirectory
                try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
                let url = dir.appendingPathComponent(UUID().uuidString)
                FileManager.default.createFile(atPath: url.path, contents: nil)
                let fh = try FileHandle(forWritingTo: url)
                defer { try? fh.close() }
                var off = 0
                while off < size {
                    if progress.isCancelled { try? FileManager.default.removeItem(at: url); completionHandler(nil, nil, NSError(domain: NSCocoaErrorDomain, code: NSUserCancelledError)); return }
                    let r = try Remote.call(["op": "read", "id": item.nid, "offset": off, "length": min(readPiece, size - off)])
                    if r.payload.isEmpty { throw NSFileProviderError(.cannotSynchronize) }
                    try fh.write(contentsOf: r.payload)
                    off += r.payload.count
                    progress.completedUnitCount = Int64(off)
                }
                completionHandler(url, item, nil)
            } catch { completionHandler(nil, nil, error) }
        }
        return progress
    }

    // just a range (video seeking, previews): macOS asks for [location, location+length); we return an aligned block at least that big
    func fetchPartialContents(for itemIdentifier: NSFileProviderItemIdentifier, version requestedVersion: NSFileProviderItemVersion,
                              request: NSFileProviderRequest, minimalRange requestedRange: NSRange, aligningTo alignment: Int,
                              options: NSFileProviderFetchContentsOptions = [],
                              completionHandler: @escaping (URL?, NSFileProviderItem?, NSRange, NSFileProviderMaterializationFlags, Error?) -> Void) -> Progress {
        let progress = Progress(totalUnitCount: 1)
        DispatchQueue.global().async {
            do {
                let item = try stat(itemIdentifier)
                let size = (item.json["size"] as? Int) ?? 0
                fplog("fetchPartialContents \(item.filename) wanted \(requestedRange.location)+\(requestedRange.length) align=\(alignment)")
                let al = max(alignment, 1)
                let start = (requestedRange.location / al) * al
                let wantEnd = max(requestedRange.location + requestedRange.length, start + readPiece)
                let end = min(size, ((wantEnd + al - 1) / al) * al)
                if end <= start { completionHandler(nil, nil, NSRange(location: 0, length: 0), [], NSFileProviderError(.cannotSynchronize)); return }
                var data = Data()
                var off = start
                while off < end {
                    let r = try Remote.call(["op": "read", "id": item.nid, "offset": off, "length": end - off])
                    if r.payload.isEmpty { break }
                    data.append(r.payload); off += r.payload.count
                }
                let managerDir = try? NSFileProviderManager(for: self.domain)?.temporaryDirectoryURL()
                let dir = managerDir ?? FileManager.default.temporaryDirectory
                try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
                let url = dir.appendingPathComponent(UUID().uuidString)
                // Apple: the range must sit at its REAL offset in the temp file (the parts before/after may be sparse holes)
                FileManager.default.createFile(atPath: url.path, contents: nil)
                let fh = try FileHandle(forWritingTo: url)
                try fh.truncate(atOffset: UInt64(start))
                try fh.seek(toOffset: UInt64(start))
                try fh.write(contentsOf: data)
                try fh.close()
                fplog("partial ready: range \(start)+\(data.count) (size \(size)) in \(dir.path) managerDir=\(managerDir != nil)")
                completionHandler(url, item, NSRange(location: start, length: data.count), [], nil)
            } catch { fplog("partial FAILED: \(error)"); completionHandler(nil, nil, NSRange(location: 0, length: 0), [], error) }
        }
        return progress
    }

    // MARK: changes (stage 1: folders, rename/move, delete - no file contents yet)

    private func finish(_ item: RemoteItem, _ completion: (NSFileProviderItem?, NSFileProviderItemFields, Bool, Error?) -> Void) {
        completion(item, [], false, nil)
        NSFileProviderManager(for: domain)?.signalEnumerator(for: .workingSet) { _ in }     // refresh Finder at once, not in 2 s
    }

    func createItem(basedOn itemTemplate: NSFileProviderItem, fields: NSFileProviderItemFields, contents url: URL?,
                    options: NSFileProviderCreateItemOptions = [], request: NSFileProviderRequest,
                    completionHandler: @escaping (NSFileProviderItem?, NSFileProviderItemFields, Bool, Error?) -> Void) -> Progress {
        let progress = Progress(totalUnitCount: 1)
        DispatchQueue.global().async {
            guard let parent = nodeId(itemTemplate.parentItemIdentifier) else {
                completionHandler(nil, [], false, NSFileProviderError(.noSuchItem)); return
            }
            do {
                if itemTemplate.contentType == .folder {
                    let r = try Remote.call(["op": "mkdir", "parent": parent, "name": itemTemplate.filename])
                    guard let j = r.head["item"] as? [String: Any] else { throw NSFileProviderError(.cannotSynchronize) }
                    fplog("mkdir \(itemTemplate.filename) in \(parent)")
                    self.finish(RemoteItem(j), completionHandler)
                } else if itemTemplate.contentType == .symbolicLink || itemTemplate.contentType == .aliasFile {
                    completionHandler(nil, [], false, NSFileProviderError(.excludedFromSync))       // links are not stored in the drive
                } else {
                    let item = try putFile(from: url, target: ["parent": parent, "name": itemTemplate.filename,
                                                               "replace": options.contains(.mayAlreadyExist)], progress: progress)
                    fplog("created file \(itemTemplate.filename) (\(item.json["size"] ?? 0) bytes) in \(parent)")
                    if item.isStillUploading { Evictions.add(item.nid) }
                    self.finish(item, completionHandler)
                }
            } catch { fplog("createItem failed: \(error)"); completionHandler(nil, [], false, error) }
        }
        return progress
    }

    func modifyItem(_ item: NSFileProviderItem, baseVersion version: NSFileProviderItemVersion, changedFields: NSFileProviderItemFields,
                    contents newContents: URL?, options: NSFileProviderModifyItemOptions = [], request: NSFileProviderRequest,
                    completionHandler: @escaping (NSFileProviderItem?, NSFileProviderItemFields, Bool, Error?) -> Void) -> Progress {
        let progress = Progress(totalUnitCount: 1)
        DispatchQueue.global().async {
            guard let id = nodeId(item.itemIdentifier) else { completionHandler(nil, [], false, NSFileProviderError(.noSuchItem)); return }
            do {
                var cur = try stat(item.itemIdentifier)
                if changedFields.contains(.contents) && !cur.isFolder {                           // new bytes for an existing file
                    cur = try putFile(from: newContents, target: ["id": id], progress: progress)
                    fplog("rewrote file \(id) (\(cur.json["size"] ?? 0) bytes)")
                    if cur.isStillUploading { Evictions.add(id) }
                }
                if changedFields.contains(.parentItemIdentifier) && item.parentItemIdentifier == .trashContainer {
                    if !cur.inTrash { _ = try Remote.call(["op": "delete", "id": id]) }           // Move to Trash
                    fplog("trash \(id)")
                    self.finish(try stat(item.itemIdentifier), completionHandler); return
                }
                if cur.inTrash {                                                                // Put Back / drag out of the Trash
                    let r = try Remote.call(["op": "restore", "id": id])
                    guard let j = r.head["item"] as? [String: Any] else { throw NSFileProviderError(.cannotSynchronize) }
                    cur = RemoteItem(j); fplog("restore \(id)")
                }
                if let parent = nodeId(item.parentItemIdentifier), (parent != (cur.json["parent"] as? Int) || item.filename != cur.filename) {
                    let r = try Remote.call(["op": "rename", "id": id, "parent": parent, "name": item.filename])
                    guard let j = r.head["item"] as? [String: Any] else { throw NSFileProviderError(.cannotSynchronize) }
                    fplog("rename/move \(id) -> \(parent)/\(item.filename)")
                    cur = RemoteItem(j)
                }
                self.finish(cur, completionHandler)
            } catch { completionHandler(nil, [], false, error) }
        }
        return progress
    }

    func deleteItem(identifier: NSFileProviderItemIdentifier, baseVersion version: NSFileProviderItemVersion,
                    options: NSFileProviderDeleteItemOptions = [], request: NSFileProviderRequest,
                    completionHandler: @escaping (Error?) -> Void) -> Progress {
        DispatchQueue.global().async {
            guard let id = nodeId(identifier) else { completionHandler(NSFileProviderError(.noSuchItem)); return }
            do {
                _ = try Remote.call(["op": "delete", "id": id])
                fplog("delete \(id) (to the drive's trash)")
                completionHandler(nil)
                NSFileProviderManager(for: self.domain)?.signalEnumerator(for: .workingSet) { _ in }
            } catch let e as NSFileProviderError where e.code == .noSuchItem { completionHandler(nil) }    // already gone is fine
            catch { completionHandler(error) }
        }
        return Progress()
    }
}
