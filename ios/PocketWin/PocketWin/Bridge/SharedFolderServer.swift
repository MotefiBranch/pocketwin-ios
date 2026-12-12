import Foundation
import Network

struct WebDAVHTTPResponse: Equatable {
    let statusCode: Int
    let statusText: String
    let headers: [String: String]
    let body: Data

    func serialize() -> Data {
        var head = "HTTP/1.1 \(statusCode) \(statusText)\r\n"
        var allHeaders = headers
        allHeaders["Content-Length"] = "\(body.count)"
        allHeaders["Connection"] = "close"
        for (k, v) in allHeaders.sorted(by: { $0.key < $1.key }) {
            head += "\(k): \(v)\r\n"
        }
        head += "\r\n"
        var data = Data(head.utf8)
        data.append(body)
        return data
    }
}

struct WebDAVHandler {
    let sharedRoot: URL
    let gamesRoot: URL
    private let fileManager: FileManager

    init(sharedRoot: URL, gamesRoot: URL, fileManager: FileManager = .default) {
        self.sharedRoot = sharedRoot
        self.gamesRoot = gamesRoot
        self.fileManager = fileManager
    }

    func resolveSafeURL(for requestPath: String) -> URL? {
        let strippedQuery = requestPath.split(separator: "?", maxSplits: 1).first.map(String.init) ?? "/"
        var decoded = strippedQuery.removingPercentEncoding ?? strippedQuery
        if decoded.hasPrefix("/DavWWWRoot") {
            decoded = String(decoded.dropFirst("/DavWWWRoot".count))
        }
        if decoded.isEmpty { decoded = "/" }

        let components = decoded.split(separator: "/").map(String.init)
        if components.contains("..") || components.contains(".") {
            return nil
        }

        let targetRoot: URL
        let relComponents: [String]
        if components.first == "Games" {
            targetRoot = gamesRoot
            relComponents = Array(components.dropFirst())
        } else {
            targetRoot = sharedRoot
            relComponents = components
        }

        var url = targetRoot
        for part in relComponents {
            url.appendPathComponent(part)
        }
        let std = url.standardizedFileURL.path
        let rootStd = targetRoot.standardizedFileURL.path
        guard std == rootStd || std.hasPrefix(rootStd + "/") else {
            return nil
        }
        return url
    }

    func handleRequest(method: String, path: String, headers: [String: String], body: Data) -> WebDAVHTTPResponse {
        let upper = method.uppercased()
        if upper == "OPTIONS" {
            return WebDAVHTTPResponse(
                statusCode: 200,
                statusText: "OK",
                headers: [
                    "DAV": "1, 2",
                    "Allow": "OPTIONS, GET, HEAD, PUT, DELETE, MKCOL, PROPFIND",
                    "MS-Author-Via": "DAV"
                ],
                body: Data()
            )
        }

        guard let targetURL = resolveSafeURL(for: path) else {
            return WebDAVHTTPResponse(statusCode: 403, statusText: "Forbidden", headers: [:], body: Data())
        }

        switch upper {
        case "GET", "HEAD":
            var isDir: ObjCBool = false
            guard fileManager.fileExists(atPath: targetURL.path, isDirectory: &isDir), !isDir.boolValue,
                  let data = try? Data(contentsOf: targetURL) else {
                return WebDAVHTTPResponse(statusCode: 404, statusText: "Not Found", headers: [:], body: Data())
            }
            return WebDAVHTTPResponse(
                statusCode: 200,
                statusText: "OK",
                headers: ["Content-Type": "application/octet-stream"],
                body: upper == "HEAD" ? Data() : data
            )

        case "PUT":
            do {
                try fileManager.createDirectory(at: targetURL.deletingLastPathComponent(), withIntermediateDirectories: true)
                try body.write(to: targetURL, options: .atomic)
                return WebDAVHTTPResponse(statusCode: 201, statusText: "Created", headers: [:], body: Data())
            } catch {
                return WebDAVHTTPResponse(statusCode: 500, statusText: "Internal Server Error", headers: [:], body: Data())
            }

        case "MKCOL":
            do {
                try fileManager.createDirectory(at: targetURL, withIntermediateDirectories: false)
                return WebDAVHTTPResponse(statusCode: 201, statusText: "Created", headers: [:], body: Data())
            } catch {
                return WebDAVHTTPResponse(statusCode: 405, statusText: "Method Not Allowed", headers: [:], body: Data())
            }

        case "DELETE":
            guard fileManager.fileExists(atPath: targetURL.path) else {
                return WebDAVHTTPResponse(statusCode: 404, statusText: "Not Found", headers: [:], body: Data())
            }
            do {
                try fileManager.removeItem(at: targetURL)
                return WebDAVHTTPResponse(statusCode: 204, statusText: "No Content", headers: [:], body: Data())
            } catch {
                return WebDAVHTTPResponse(statusCode: 500, statusText: "Internal Server Error", headers: [:], body: Data())
            }

        case "PROPFIND":
            return handlePropfind(targetURL: targetURL, requestPath: path, depth: headers["depth"] ?? headers["Depth"] ?? "1")

        default:
            return WebDAVHTTPResponse(statusCode: 405, statusText: "Method Not Allowed", headers: [:], body: Data())
        }
    }

    private func handlePropfind(targetURL: URL, requestPath: String, depth: String) -> WebDAVHTTPResponse {
        var isDir: ObjCBool = false
        guard fileManager.fileExists(atPath: targetURL.path, isDirectory: &isDir) else {
            return WebDAVHTTPResponse(statusCode: 404, statusText: "Not Found", headers: [:], body: Data())
        }

        var entries: [(href: String, isDir: Bool, size: Int64)] = []
        let cleanHref = requestPath.hasSuffix("/") || !isDir.boolValue ? requestPath : requestPath + "/"
        let rootSize = (try? fileManager.attributesOfItem(atPath: targetURL.path)[.size] as? NSNumber)?.int64Value ?? 0
        entries.append((cleanHref, isDir.boolValue, rootSize))

        if isDir.boolValue && depth != "0" {
            if targetURL.standardizedFileURL == sharedRoot.standardizedFileURL {
                let gamesHref = cleanHref == "/" ? "/Games/" : cleanHref + "Games/"
                entries.append((gamesHref, true, 0))
            }
            if let children = try? fileManager.contentsOfDirectory(
                at: targetURL,
                includingPropertiesForKeys: [.isDirectoryKey, .fileSizeKey],
                options: [.skipsHiddenFiles]
            ) {
                for child in children {
                    let values = try? child.resourceValues(forKeys: [.isDirectoryKey, .fileSizeKey])
                    let childIsDir = values?.isDirectory ?? false
                    let childSize = Int64(values?.fileSize ?? 0)
                    let encoded = child.lastPathComponent.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? child.lastPathComponent
                    let href = cleanHref + encoded + (childIsDir ? "/" : "")
                    entries.append((href, childIsDir, childSize))
                }
            }
        }

        var xml = "<?xml version=\"1.0\" encoding=\"utf-8\"?>\n<D:multistatus xmlns:D=\"DAV:\">\n"
        for item in entries {
            xml += "<D:response><D:href>\(escapeXML(item.href))</D:href><D:propstat><D:prop>"
            if item.isDir {
                xml += "<D:resourcetype><D:collection/></D:resourcetype>"
            } else {
                xml += "<D:resourcetype/><D:getcontentlength>\(item.size)</D:getcontentlength>"
            }
            xml += "</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>\n"
        }
        xml += "</D:multistatus>"

        return WebDAVHTTPResponse(
            statusCode: 207,
            statusText: "Multi-Status",
            headers: ["Content-Type": "application/xml; charset=utf-8"],
            body: Data(xml.utf8)
        )
    }

    private func escapeXML(_ value: String) -> String {
        value
            .replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
    }
}

struct GuestLaunchManifest: Codable {
    let exePath: String
    let workingDir: String
    let args: String
    let sharedDrive: String
    let webdavUrl: String
    let autoShutdown: Bool
    let debugShell: Bool
    let waitTimeoutSec: Int
}

final class SharedFolderServer: ObservableObject {
    @Published private(set) var port: UInt16 = 8080
    @Published private(set) var isRunning = false

    private let handler: WebDAVHandler
    private var listener: NWListener?
    private let queue = DispatchQueue(label: "com.pocketwin.webdav")

    init(sharedRoot: URL, gamesRoot: URL) {
        self.handler = WebDAVHandler(sharedRoot: sharedRoot, gamesRoot: gamesRoot)
    }

    func start(preferredPort: UInt16 = 8080) {
        guard listener == nil else { return }
        let nwPort = NWEndpoint.Port(rawValue: preferredPort) ?? 8080
        guard let newListener = try? NWListener(using: .tcp, on: nwPort) else { return }
        newListener.stateUpdateHandler = { [weak self] state in
            DispatchQueue.main.async {
                if case .ready = state {
                    self?.port = newListener.port?.rawValue ?? preferredPort
                    self?.isRunning = true
                }
            }
        }
        newListener.newConnectionHandler = { [weak self] conn in
            self?.handleConnection(conn)
        }
        newListener.start(queue: queue)
        listener = newListener
    }

    func stop() {
        listener?.cancel()
        listener = nil
        DispatchQueue.main.async {
            self.isRunning = false
        }
    }

    func writeLaunchManifest(for game: GameEntry) throws {
        let windowsRel = game.exeRelativePath.replacingOccurrences(of: "/", with: "\\")
        let windowsFolder = game.folderName.replacingOccurrences(of: "/", with: "\\")
        let fullExe = "Z:\\Games\\\(windowsFolder)\\\(windowsRel)"
        let workingDir = (fullExe as NSString).deletingLastPathComponent
        let manifest = GuestLaunchManifest(
            exePath: fullExe,
            workingDir: workingDir,
            args: game.effectiveLaunchArguments(),
            sharedDrive: "Z:",
            webdavUrl: "http://10.0.2.2:\(port)/",
            autoShutdown: game.autoShutdown,
            debugShell: game.debugShell,
            waitTimeoutSec: 30
        )
        let data = try JSONEncoder().encode(manifest)
        let manifestURL = handler.sharedRoot.appendingPathComponent("_launch.json")
        try data.write(to: manifestURL, options: .atomic)
    }

    private func handleConnection(_ connection: NWConnection) {
        connection.start(queue: queue)
        connection.receive(minimumIncompleteLength: 1, maximumLength: 262_144) { [weak self] data, _, _, _ in
            guard let self, let data, !data.isEmpty else {
                connection.cancel()
                return
            }
            let response = self.processRawHTTP(data)
            connection.send(content: response.serialize(), completion: .contentProcessed { _ in
                connection.cancel()
            })
        }
    }

    private func processRawHTTP(_ data: Data) -> WebDAVHTTPResponse {
        let separator = Data("\r\n\r\n".utf8)
        guard let range = data.range(of: separator) else {
            return WebDAVHTTPResponse(statusCode: 400, statusText: "Bad Request", headers: [:], body: Data())
        }
        let headerString = String(decoding: data[..<range.lowerBound], as: UTF8.self)
        let body = data[range.upperBound...]
        let lines = headerString.components(separatedBy: "\r\n")
        guard let requestLine = lines.first else {
            return WebDAVHTTPResponse(statusCode: 400, statusText: "Bad Request", headers: [:], body: Data())
        }
        let parts = requestLine.split(separator: " ", maxSplits: 2).map(String.init)
        guard parts.count >= 2 else {
            return WebDAVHTTPResponse(statusCode: 400, statusText: "Bad Request", headers: [:], body: Data())
        }
        var headers: [String: String] = [:]
        for line in lines.dropFirst() {
            let kv = line.split(separator: ":", maxSplits: 1)
            if kv.count == 2 {
                headers[String(kv[0]).trimmingCharacters(in: .whitespaces)] =
                    String(kv[1]).trimmingCharacters(in: .whitespaces)
            }
        }
        return handler.handleRequest(method: parts[0], path: parts[1], headers: headers, body: Data(body))
    }
}
