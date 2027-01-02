import Foundation
import SwiftUI

@MainActor
final class AppModel: ObservableObject {
    enum Connection: Equatable {
        case notConfigured
        case connecting
        case online
        case offline(String)

        var isOnline: Bool {
            if case .online = self { return true }
            return false
        }

        var isBusy: Bool {
            if case .connecting = self { return true }
            return false
        }

        var label: String {
            switch self {
            case .notConfigured: return "Not connected"
            case .connecting: return "Connecting…"
            case .online: return "PC online"
            case .offline: return "PC offline"
            }
        }

        var detail: String {
            switch self {
            case .notConfigured: return "Add your PC bridge address to get started."
            case .connecting: return "Looking for the PocketWin bridge on your PC…"
            case .online: return "Connected to your PC."
            case .offline(let message): return message
            }
        }

        var isFailure: Bool {
            if case .offline = self { return true }
            return false
        }
    }

    @Published private(set) var connection: Connection = .notConfigured
    @Published private(set) var games: [CatalogGame] = []
    @Published private(set) var metadataByGame: [String: GameMetadata] = [:]
    @Published private(set) var metadataErrors: [String: String] = [:]
    @Published private(set) var baseURL: String = ""
    @Published private(set) var api: BridgeAPI?
    @Published private(set) var launchingGameID: String?
    @Published private(set) var wakingBridge = false
    @Published var playAlert: PlayAlert?

    /// Called on the main actor once the bridge has prepared Apollo and the
    /// game for a VoidLink stream. VoidLink's host flow picks it up from here.
    var onStreamReady: ((StreamConnectInfo) -> Void)?

    private var token: String?
    private var didBootstrap = false
    private var pollingTasks: [String: Task<GameMetadata?, Never>] = [:]
    private var pollingTokens: [String: UUID] = [:]
    private var coverPrefetch: Task<Void, Never>?

    init() {
        baseURL = UserDefaults.standard.string(forKey: BridgeDefaults.baseURLKey) ?? ""
        token = KeychainStore.load()
        loadCaches()
        if let api = makeAPI() {
            self.api = api
            self.connection = .connecting
        }
    }

    var hasCredentials: Bool {
        !baseURL.isEmpty && !(token ?? "").isEmpty
    }

    var isOnline: Bool { connection.isOnline }

    func metadata(for gameID: String) -> GameMetadata? {
        metadataByGame[gameID]
    }

    func isRefreshing(_ gameID: String) -> Bool {
        pollingTokens[gameID] != nil || metadataByGame[gameID]?.refreshing == true
    }

    // MARK: - Lifecycle

    func bootstrap() async {
        guard !didBootstrap else { return }
        didBootstrap = true
        guard hasCredentials, let api else {
            if !hasCredentials { connection = .notConfigured }
            return
        }
        await refreshCatalog(using: api)
    }

    @discardableResult
    func connect(serverAddress: String, token rawToken: String) async -> Bool {
        guard let normalized = BridgeEndpoint.normalize(serverAddress) else {
            connection = .offline(BridgeAPIError.invalidAddress.localizedDescription)
            return false
        }
        let cleanToken = rawToken.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanToken.isEmpty else {
            connection = .offline("Enter the pairing token printed by the bridge.")
            return false
        }
        connection = .connecting
        let candidate = BridgeAPI(baseURL: normalized, token: cleanToken)
        do {
            let remote = try await candidate.catalog()
            guard KeychainStore.save(cleanToken) else {
                connection = .offline("The pairing token could not be saved in the Keychain.")
                return false
            }
            UserDefaults.standard.set(normalized, forKey: BridgeDefaults.baseURLKey)
            baseURL = normalized
            token = cleanToken
            api = candidate
            games = remote
            connection = .online
            metadataErrors.removeAll()
            saveCaches()
            scheduleCoverPrefetch()
            return true
        } catch {
            if error is CancellationError || Task.isCancelled {
                connection = .offline("Connection check was cancelled. Tap Connect to try again.")
            } else {
                connection = .offline(Self.describe(error))
            }
            return false
        }
    }

    /// User- or launch-triggered refresh: forces the bridge to rescan its
    /// library roots so freshly downloaded games show up immediately.
    func refreshCatalog() async {
        if let api {
            await refreshCatalog(using: api)
        }
    }

    private func refreshCatalog(using api: BridgeAPI) async {
        let previous = connection
        // Keep the current status while refreshing an online connection so
        // SwiftUI's pull-to-refresh does not churn the view mid-request.
        if !previous.isOnline {
            connection = .connecting
        }
        // The refresh gesture can be cancelled by SwiftUI (scroll settling,
        // view updates). Run the request detached so a cancelled gesture can
        // never abort the HTTP call or poison the connection state.
        let result = await Task.detached(priority: .userInitiated) { () -> Result<[CatalogGame], Error> in
            do {
                return .success(try await api.refreshCatalog())
            } catch {
                return .failure(error)
            }
        }.value
        switch result {
        case .success(let remote):
            games = remote
            connection = .online
            saveCaches()
            scheduleCoverPrefetch()
        case .failure(let error):
            if error is CancellationError || Task.isCancelled {
                // A cancelled refresh is not an offline PC; restore the last
                // real state so Play and the badge stay usable.
                if previous.isOnline {
                    connection = .online
                } else if case .offline = previous {
                    connection = previous
                } else {
                    connection = .offline("Refresh was cancelled. Tap the status pill to retry.")
                }
                return
            }
            connection = .offline(Self.describe(error))
        }
    }

    /// Quietly pull the bridge's latest catalog while the library stays open.
    /// This also recovers an offline badge once the PC answers again.
    func syncCatalog() async {
        guard let api else { return }
        if connection.isBusy { return }
        let result = await Task.detached(priority: .utility) { () -> Result<[CatalogGame], Error> in
            do {
                return .success(try await api.catalog())
            } catch {
                return .failure(error)
            }
        }.value
        guard case .success(let remote) = result else { return }
        let wasOffline = !connection.isOnline
        if wasOffline {
            connection = .online
        }
        guard remote != games else { return }
        games = remote
        saveCaches()
        scheduleCoverPrefetch()
    }

    func disconnect() {
        coverPrefetch?.cancel()
        for task in pollingTasks.values { task.cancel() }
        pollingTasks.removeAll()
        pollingTokens.removeAll()
        KeychainStore.delete()
        UserDefaults.standard.removeObject(forKey: BridgeDefaults.baseURLKey)
        token = nil
        api = nil
        connection = .notConfigured
        baseURL = ""
        games = []
        metadataByGame = [:]
        metadataErrors = [:]
        playAlert = nil
        launchingGameID = nil
        saveCaches()
    }

    // MARK: - Metadata

    /// Starts (or joins) the metadata load for a game and waits until the
    /// server has finished any pending refresh. Returns the latest value.
    @discardableResult
    func loadMetadata(for gameID: String, force: Bool = false) async -> GameMetadata? {
        guard let api else { return metadataByGame[gameID] }
        if !force, let existing = pollingTasks[gameID] {
            return await existing.value
        }
        if force {
            pollingTasks[gameID]?.cancel()
            pollingTasks[gameID] = nil
            pollingTokens[gameID] = nil
        }
        let token = UUID()
        pollingTokens[gameID] = token
        let task = Task<GameMetadata?, Never> { [weak self] in
            guard let self else { return nil }
            return await self.runMetadataLoop(gameID: gameID, force: force, api: api)
        }
        pollingTasks[gameID] = task
        let result = await task.value
        if pollingTokens[gameID] == token {
            pollingTasks[gameID] = nil
            pollingTokens[gameID] = nil
        }
        return result
    }

    @discardableResult
    func setMatch(for gameID: String, request: MatchOverrideRequest) async throws -> GameMetadata {
        guard let api else {
            throw BridgeAPIError.transport("Connect to the PC bridge before changing a match.")
        }
        pollingTasks[gameID]?.cancel()
        pollingTasks[gameID] = nil
        pollingTokens[gameID] = nil
        let scheduled = try await api.setMatch(for: gameID, request: request)
        metadataByGame[gameID] = scheduled
        metadataErrors[gameID] = nil
        if let result = await loadMetadata(for: gameID) {
            return result
        }
        return scheduled
    }

    private func runMetadataLoop(gameID: String, force: Bool, api: BridgeAPI) async -> GameMetadata? {
        metadataErrors[gameID] = nil
        do {
            var current: GameMetadata
            if force {
                current = try await api.refreshMetadata(for: gameID)
            } else {
                current = try await api.metadata(for: gameID)
            }
            metadataByGame[gameID] = current
            var attempts = 0
            while !Task.isCancelled,
                  attempts < 45,
                  current.refreshing || current.status == "pending" {
                try await Task.sleep(nanoseconds: 700_000_000)
                current = try await api.metadata(for: gameID)
                metadataByGame[gameID] = current
                attempts += 1
            }
            saveCaches()
            return current
        } catch is CancellationError {
            return metadataByGame[gameID]
        } catch {
            if Task.isCancelled { return metadataByGame[gameID] }
            metadataErrors[gameID] = Self.describe(error)
            return metadataByGame[gameID]
        }
    }

    /// Fetch cover art in the background, a couple of games at a time, so the
    /// library grid fills in without blocking or hammering the PC.
    private func scheduleCoverPrefetch() {
        coverPrefetch?.cancel()
        let pendingIDs = games
            .filter { metadataByGame[$0.id] == nil }
            .prefix(30)
            .map(\.id)
        guard !pendingIDs.isEmpty else { return }
        coverPrefetch = Task { [weak self] in
            for id in pendingIDs {
                if Task.isCancelled { break }
                _ = await self?.loadMetadata(for: id)
            }
        }
    }

    // MARK: - Launch

    func play(_ game: CatalogGame) {
        guard let api else {
            playAlert = PlayAlert(
                title: "Not connected",
                message: "Add your PC bridge in Settings before launching a game."
            )
            return
        }
        guard onStreamReady != nil else {
            playAlert = PlayAlert(
                title: "Streaming unavailable",
                message: "VoidLink's stream controller is not ready yet. Try again in a moment."
            )
            return
        }
        // Never hard-block on a stale offline badge: try the bridge directly,
        // and a successful prepare also flips the connection back to online.
        guard launchingGameID == nil else { return }
        launchingGameID = game.id
        Task { [weak self] in
            guard let self else { return }
            defer { self.launchingGameID = nil }
            do {
                let info = try await self.connectStream(using: api, gameID: game.id)
                self.connection = .online
                self.onStreamReady?(info)
                await self.refreshCatalog(using: api)
            } catch {
                self.playAlert = PlayAlert(
                    title: "Could not start game",
                    message: Self.describe(error)
                )
            }
        }
    }

    /// Ask the main bridge to prepare the game. If the PC is reachable but the
    /// main bridge is not running, wake it through the always-on helper first
    /// and then retry the launch.
    private func connectStream(using api: BridgeAPI, gameID: String) async throws -> StreamConnectInfo {
        do {
            return try await api.connectStream(gameID: gameID)
        } catch let error as BridgeAPIError {
            guard case .transport(_) = error else { throw error }
            wakingBridge = true
            defer { wakingBridge = false }
            try await wakeBridge()
        } catch {
            throw error
        }
        var lastError: Error = BridgeAPIError.transport("The PC bridge did not start.")
        for attempt in 0..<4 {
            if attempt > 0 {
                try await Task.sleep(nanoseconds: 800_000_000)
            }
            do {
                return try await api.connectStream(gameID: gameID)
            } catch let error as BridgeAPIError {
                guard case .transport(_) = error else { throw error }
                lastError = error
            } catch {
                throw error
            }
        }
        throw lastError
    }

    private func wakeBridge() async throws {
        guard let api else {
            throw BridgeAPIError.transport("Connect to the PC bridge before launching a game.")
        }
        do {
            _ = try await api.wakeBridge()
        } catch let error as BridgeAPIError {
            if case .transport(_) = error {
                throw BridgeAPIError.transport(
                    "Could not reach your PC. Make sure it is on and connected to the same Wi-Fi or Tailscale network, and that the PocketWin Next wake helper is installed on the PC."
                )
            }
            throw error
        } catch {
            throw error
        }
    }

    /// Called once VoidLink's MainFrame owns the connection/stream transition.
    func completeStreamPreparation() {
        launchingGameID = nil
    }

    // MARK: - Cache and errors

    private var cacheDirectory: URL {
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        return base.appendingPathComponent("PocketWinNext", isDirectory: true)
    }

    private func cacheURL(_ name: String) -> URL {
        cacheDirectory.appendingPathComponent(name)
    }

    private func loadCaches() {
        let decoder = JSONDecoder()
        if let data = try? Data(contentsOf: cacheURL("catalog.json")),
           let cachedGames = try? decoder.decode([CatalogGame].self, from: data) {
            games = cachedGames
        }
        if let data = try? Data(contentsOf: cacheURL("metadata.json")),
           let cachedMetadata = try? decoder.decode([String: GameMetadata].self, from: data) {
            metadataByGame = cachedMetadata
        }
    }

    private func saveCaches() {
        do {
            try FileManager.default.createDirectory(at: cacheDirectory, withIntermediateDirectories: true)
            let encoder = JSONEncoder()
            let catalogData = try encoder.encode(games)
            try catalogData.write(to: cacheURL("catalog.json"), options: .atomic)
            let metadataData = try encoder.encode(metadataByGame)
            try metadataData.write(to: cacheURL("metadata.json"), options: .atomic)
        } catch {
            // Cache persistence is best-effort; the live bridge remains usable.
        }
    }

    private func makeAPI() -> BridgeAPI? {
        guard !baseURL.isEmpty, let token, !token.isEmpty else { return nil }
        guard let normalized = BridgeEndpoint.normalize(baseURL), normalized == baseURL else {
            return nil
        }
        return BridgeAPI(baseURL: baseURL, token: token)
    }

    static func describe(_ error: Error) -> String {
        if let localized = error as? LocalizedError, let description = localized.errorDescription {
            return description
        }
        return error.localizedDescription
    }
}
