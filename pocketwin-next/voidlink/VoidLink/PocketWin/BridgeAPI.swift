import Foundation

enum BridgeAPIError: LocalizedError {
    case invalidAddress
    case unauthorized
    case server(status: Int, message: String)
    case transport(String)
    case decoding

    var errorDescription: String? {
        switch self {
        case .invalidAddress:
            return "Enter a valid PC address, for example http://192.168.0.11:9780."
        case .unauthorized:
            return "The PC rejected the pairing token. Check the token printed by the bridge."
        case .server(_, let message):
            return message
        case .transport(let message):
            return message
        case .decoding:
            return "The PC bridge sent a response this app could not read."
        }
    }
}

/// Stateless client for the PocketWin Next PC bridge. All endpoints except
/// `/health` require the pairing token as a bearer credential.
final class BridgeAPI: @unchecked Sendable {
    /// The always-on PC wake helper listens next to the main bridge API port.
    static let wakePort = 9781

    let baseURL: String
    private let token: String
    private let session: URLSession
    private let wakeSession: URLSession

    init(baseURL: String, token: String) {
        self.baseURL = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        self.token = token
        let configuration = URLSessionConfiguration.ephemeral
        configuration.timeoutIntervalForRequest = 10
        configuration.timeoutIntervalForResource = 20
        configuration.waitsForConnectivity = false
        configuration.requestCachePolicy = .reloadIgnoringLocalCacheData
        configuration.httpShouldSetCookies = false
        configuration.httpCookieAcceptPolicy = .never
        self.session = URLSession(configuration: configuration)
        // Starting the bridge can take several seconds while the wake helper
        // waits for its health check, so give that one request more time.
        let wakeConfiguration = URLSessionConfiguration.ephemeral
        wakeConfiguration.timeoutIntervalForRequest = 35
        wakeConfiguration.timeoutIntervalForResource = 40
        wakeConfiguration.waitsForConnectivity = false
        wakeConfiguration.requestCachePolicy = .reloadIgnoringLocalCacheData
        wakeConfiguration.httpShouldSetCookies = false
        wakeConfiguration.httpCookieAcceptPolicy = .never
        self.wakeSession = URLSession(configuration: wakeConfiguration)
    }

    // MARK: - Public calls

    func health() async throws -> BridgeHealth {
        try await send("GET", "/health")
    }

    func catalog() async throws -> [CatalogGame] {
        let response: CatalogResponse = try await send("GET", "/catalog")
        return response.games
    }

    /// Ask the bridge to rescan its library roots and return the fresh list.
    func refreshCatalog() async throws -> [CatalogGame] {
        let response: CatalogResponse = try await send("POST", "/catalog/refresh")
        return response.games
    }

    func metadata(for gameID: String) async throws -> GameMetadata {
        try await send("GET", "/games/\(escape(gameID))/metadata")
    }

    func refreshMetadata(for gameID: String) async throws -> GameMetadata {
        try await send("POST", "/games/\(escape(gameID))/refresh")
    }

    func setMatch(for gameID: String, request: MatchOverrideRequest) async throws -> GameMetadata {
        let body = try JSONEncoder().encode(request)
        return try await send("PUT", "/games/\(escape(gameID))/match", body: body)
    }

    /// Prepare Apollo and the game on the PC bridge, returning the Apollo host
    /// and app IDs that VoidLink should connect to and stream.
    func connectStream(gameID: String) async throws -> StreamConnectInfo {
        try await send("POST", "/games/\(escape(gameID))/stream/connect")
    }

    /// Submit the pairing PIN VoidLink generated so the bridge can approve it
    /// against Apollo's local admin API without showing a PIN prompt.
    func approveApolloPairing(pin: String, wait: Bool = false) async throws -> ApolloPairResult {
        let body = try JSONEncoder().encode(ApolloPairRequest(pin: pin, wait: wait, grant: nil))
        return try await send("POST", "/apollo/pair", body: body)
    }

    /// After VoidLink's Moonlight pairing handshake completes, grant the new
    /// Apollo client launch + input permissions.
    func grantApolloClientPermissions() async throws -> ApolloPairResult {
        let body = try JSONEncoder().encode(ApolloPairRequest(pin: nil, wait: nil, grant: true))
        return try await send("POST", "/apollo/pair", body: body)
    }

    /// Ask the PC's always-on wake helper to start the main bridge when it is
    /// not running. The helper answers only after the bridge health check
    /// succeeds (or reports a timeout/registration error as a server error).
    func wakeBridge() async throws -> WakeResult {
        guard var wakeComponents = URLComponents(string: baseURL),
              let host = wakeComponents.host, !host.isEmpty
        else { throw BridgeAPIError.invalidAddress }
        wakeComponents.scheme = "http"
        wakeComponents.port = Self.wakePort
        wakeComponents.path = "/wake"
        wakeComponents.query = nil
        wakeComponents.fragment = nil
        guard let url = wakeComponents.url else { throw BridgeAPIError.invalidAddress }

        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 35
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = Data("{}".utf8)

        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await wakeSession.data(for: request)
        } catch is CancellationError {
            throw CancellationError()
        } catch let error as URLError {
            switch error.code {
            case .cancelled:
                throw CancellationError()
            case .cannotConnectToHost, .cannotFindHost, .timedOut, .notConnectedToInternet,
                 .networkConnectionLost, .dnsLookupFailed, .secureConnectionFailed:
                throw BridgeAPIError.transport("The PC wake helper could not be reached.")
            default:
                throw BridgeAPIError.transport(error.localizedDescription)
            }
        } catch {
            throw BridgeAPIError.transport(error.localizedDescription)
        }
        guard let http = response as? HTTPURLResponse else {
            throw BridgeAPIError.transport("The PC wake helper response was not valid.")
        }
        guard (200..<300).contains(http.statusCode) else {
            throw errorFrom(status: http.statusCode, body: data)
        }
        do {
            return try JSONDecoder().decode(WakeResult.self, from: data)
        } catch {
            throw BridgeAPIError.decoding
        }
    }

    func imageData(path: String) async throws -> Data {
        guard let url = url(for: path) else { throw BridgeAPIError.invalidAddress }
        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        let (data, response) = try await perform(request)
        guard let http = response as? HTTPURLResponse else {
            throw BridgeAPIError.transport("The PC image response was not valid.")
        }
        guard (200..<300).contains(http.statusCode) else {
            throw errorFrom(status: http.statusCode, body: data)
        }
        return data
    }

    // MARK: - Transport

    private func escape(_ value: String) -> String {
        value.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? value
    }

    private func url(for path: String) -> URL? {
        var suffix = path.hasPrefix("/") ? path : "/" + path
        if suffix.hasPrefix("/api/v1") {
            suffix.removeFirst("/api/v1".count)
        }
        if suffix.isEmpty { suffix = "/" }
        return URL(string: baseURL + suffix)
    }

    private func perform(_ request: URLRequest) async throws -> (Data, URLResponse) {
        do {
            return try await session.data(for: request)
        } catch is CancellationError {
            throw CancellationError()
        } catch let error as URLError {
            switch error.code {
            case .cancelled:
                throw CancellationError()
            case .cannotConnectToHost, .cannotFindHost, .timedOut, .notConnectedToInternet,
                 .networkConnectionLost, .dnsLookupFailed, .secureConnectionFailed:
                throw BridgeAPIError.transport(
                    "Could not reach the PC bridge. Make sure the PC is awake and the bridge is running on the same Wi-Fi or Tailscale network."
                )
            default:
                throw BridgeAPIError.transport(error.localizedDescription)
            }
        } catch {
            throw BridgeAPIError.transport(error.localizedDescription)
        }
    }

    private func send<T: Decodable>(_ method: String, _ path: String, body: Data? = nil) async throws -> T {
        guard let url = url(for: path) else { throw BridgeAPIError.invalidAddress }
        var request = URLRequest(url: url)
        request.httpMethod = method
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        if let body {
            request.httpBody = body
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        let (data, response) = try await perform(request)
        guard let http = response as? HTTPURLResponse else {
            throw BridgeAPIError.transport("The PC bridge response was not valid.")
        }
        guard (200..<300).contains(http.statusCode) else {
            throw errorFrom(status: http.statusCode, body: data)
        }
        do {
            return try JSONDecoder().decode(T.self, from: data)
        } catch {
            throw BridgeAPIError.decoding
        }
    }

    private func errorFrom(status: Int, body: Data) -> BridgeAPIError {
        if status == 401 { return .unauthorized }
        if let envelope = try? JSONDecoder().decode(ApiErrorEnvelope.self, from: body) {
            return .server(status: status, message: envelope.error.message)
        }
        return .server(status: status, message: "The PC bridge returned HTTP \(status).")
    }
}
