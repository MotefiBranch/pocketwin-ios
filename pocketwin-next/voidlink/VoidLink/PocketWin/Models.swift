import Foundation

struct CatalogGame: Codable, Identifiable, Hashable {
    let id: String
    var title: String
    let folderName: String
    let engine: String
    var lastPlayedAt: String

    private enum CodingKeys: String, CodingKey {
        case id, title, folderName, engine, lastPlayedAt
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        id = try container.decode(String.self, forKey: .id)
        title = try container.decode(String.self, forKey: .title)
        folderName = try container.decodeIfPresent(String.self, forKey: .folderName) ?? ""
        engine = try container.decodeIfPresent(String.self, forKey: .engine) ?? ""
        lastPlayedAt = try container.decodeIfPresent(String.self, forKey: .lastPlayedAt) ?? ""
    }

    var subtitle: String {
        let trimmed = title.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? "Untitled game" : trimmed
    }
}

struct CatalogResponse: Codable {
    let games: [CatalogGame]
}

struct GameImage: Codable, Identifiable, Hashable {
    let id: String
    let source: String
    let width: Int
    let height: Int
    let thumbPath: String
    let displayPath: String
}

struct SourceAlternative: Codable, Hashable, Identifiable {
    let title: String
    let url: String
    var id: String { url }
}

struct SourceInfo: Codable, Equatable {
    var matched: Bool
    var url: String
    var confidence: Double
    var alternatives: [SourceAlternative]
    var error: String
    var needsAuth: Bool

    private enum CodingKeys: String, CodingKey {
        case matched, url, confidence, alternatives, error, needsAuth
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        matched = try container.decodeIfPresent(Bool.self, forKey: .matched) ?? false
        url = try container.decodeIfPresent(String.self, forKey: .url) ?? ""
        confidence = try container.decodeIfPresent(Double.self, forKey: .confidence) ?? 0
        alternatives = try container.decodeIfPresent([SourceAlternative].self, forKey: .alternatives) ?? []
        error = try container.decodeIfPresent(String.self, forKey: .error) ?? ""
        needsAuth = try container.decodeIfPresent(Bool.self, forKey: .needsAuth) ?? false
    }
}

struct GameMetadata: Codable, Equatable {
    var gameId: String
    var status: String
    var title: String
    var developer: String
    var version: String
    var updated: String
    var description: String
    var tags: [String]
    var genres: [String]
    var images: [GameImage]
    var sources: [String: SourceInfo]?
    var warnings: [String]
    var fetchedAt: String
    var lastAttemptAt: String
    var stale: Bool
    var refreshing: Bool
    var cacheHit: Bool
    var refreshScheduled: Bool?

    private enum CodingKeys: String, CodingKey {
        case gameId, status, title, developer, version, updated, description
        case tags, genres, images, sources, warnings
        case fetchedAt, lastAttemptAt, stale, refreshing, cacheHit, refreshScheduled
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        gameId = try container.decode(String.self, forKey: .gameId)
        status = try container.decodeIfPresent(String.self, forKey: .status) ?? "pending"
        title = try container.decodeIfPresent(String.self, forKey: .title) ?? ""
        developer = try container.decodeIfPresent(String.self, forKey: .developer) ?? ""
        version = try container.decodeIfPresent(String.self, forKey: .version) ?? ""
        updated = try container.decodeIfPresent(String.self, forKey: .updated) ?? ""
        description = try container.decodeIfPresent(String.self, forKey: .description) ?? ""
        tags = try container.decodeIfPresent([String].self, forKey: .tags) ?? []
        genres = try container.decodeIfPresent([String].self, forKey: .genres) ?? []
        images = try container.decodeIfPresent([GameImage].self, forKey: .images) ?? []
        sources = try container.decodeIfPresent([String: SourceInfo].self, forKey: .sources)
        warnings = try container.decodeIfPresent([String].self, forKey: .warnings) ?? []
        fetchedAt = try container.decodeIfPresent(String.self, forKey: .fetchedAt) ?? ""
        lastAttemptAt = try container.decodeIfPresent(String.self, forKey: .lastAttemptAt) ?? ""
        stale = try container.decodeIfPresent(Bool.self, forKey: .stale) ?? false
        refreshing = try container.decodeIfPresent(Bool.self, forKey: .refreshing) ?? false
        cacheHit = try container.decodeIfPresent(Bool.self, forKey: .cacheHit) ?? false
        refreshScheduled = try container.decodeIfPresent(Bool.self, forKey: .refreshScheduled)
    }

    static func placeholder(for game: CatalogGame) -> GameMetadata {
        GameMetadata(
            gameId: game.id,
            status: "pending",
            title: game.title,
            developer: "",
            version: "",
            updated: "",
            description: "",
            tags: [],
            genres: [],
            images: [],
            sources: [:],
            warnings: [],
            fetchedAt: "",
            lastAttemptAt: "",
            stale: false,
            refreshing: true,
            cacheHit: false,
            refreshScheduled: nil
        )
    }

    init(
        gameId: String,
        status: String,
        title: String,
        developer: String,
        version: String,
        updated: String,
        description: String,
        tags: [String],
        genres: [String],
        images: [GameImage],
        sources: [String: SourceInfo]?,
        warnings: [String],
        fetchedAt: String,
        lastAttemptAt: String,
        stale: Bool,
        refreshing: Bool,
        cacheHit: Bool,
        refreshScheduled: Bool?
    ) {
        self.gameId = gameId
        self.status = status
        self.title = title
        self.developer = developer
        self.version = version
        self.updated = updated
        self.description = description
        self.tags = tags
        self.genres = genres
        self.images = images
        self.sources = sources
        self.warnings = warnings
        self.fetchedAt = fetchedAt
        self.lastAttemptAt = lastAttemptAt
        self.stale = stale
        self.refreshing = refreshing
        self.cacheHit = cacheHit
        self.refreshScheduled = refreshScheduled
    }

    var displayTitle: String {
        let trimmed = title.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? "Untitled game" : trimmed
    }

    var f95: SourceInfo? { sources?["f95"] }
    var lewdcorner: SourceInfo? { sources?["lewdcorner"] }

    var hasUsefulContent: Bool {
        status == "ready" || status == "partial"
    }

    var isBlocked: Bool { status == "blocked" }

    var allLabels: [String] {
        var seen = Set<String>()
        var result: [String] = []
        for label in genres + tags {
            let cleaned = label.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !cleaned.isEmpty else { continue }
            let key = cleaned.lowercased()
            if seen.insert(key).inserted {
                result.append(cleaned)
            }
        }
        return result
    }

    var hasF95Content: Bool {
        guard let f95 else { return false }
        return f95.matched
    }

    var hasLewdCornerContent: Bool {
        guard let lewdcorner else { return false }
        return lewdcorner.matched
    }
}

struct LaunchResponse: Codable {
    let ok: Bool
    let gameId: String
    let pid: Int
    let alreadyRunning: Bool
}

struct MatchOverrideRequest: Encodable {
    let f95Url: String
    let lewdcornerUrl: String
    let title: String
    let developer: String
}

struct LaunchRequest: Encodable {
    let extraArgs: [String]
}

struct BridgeHealth: Decodable {
    let streamPort: Int?
    let streamProtocol: String?
}

/// Response of the PC wake helper's `POST /wake` (port 9781), which starts
/// the main bridge when it is not running and waits until it answers.
struct WakeResult: Decodable {
    let ok: Bool
    let alreadyRunning: Bool?
    let started: Bool?

    enum CodingKeys: String, CodingKey {
        case ok
        case alreadyRunning = "already_running"
        case started
    }
}

/// Response of `POST /games/<id>/stream/connect`: the game is launched (or
/// already running) and its Apollo app entry is synced. VoidLink uses these
/// fields to open its own host/stream flow directly.
struct StreamConnectInfo: Decodable, Equatable {
    let gameID: String
    let title: String
    let host: String
    let httpPort: Int
    let httpsPort: Int
    let appUUID: String
    let appName: String
    let alreadyRunning: Bool

    enum CodingKeys: String, CodingKey {
        case gameID = "game_id"
        case title
        case host
        case httpPort = "http_port"
        case httpsPort = "https_port"
        case appUUID = "app_uuid"
        case appName = "app_name"
        case alreadyRunning = "already_running"
    }
}

struct ApiErrorEnvelope: Decodable {
    let error: ApiErrorPayload

    struct ApiErrorPayload: Decodable {
        let code: String
        let message: String
    }
}

struct PlayAlert: Identifiable {
    let id = UUID()
    let title: String
    let message: String
}


struct ApolloPairRequest: Encodable {
    let pin: String?
    let wait: Bool?
    let grant: Bool?
}

struct ApolloPairResult: Decodable {
    let status: Bool
    let clientPermissionsGranted: Bool?
    let pending: Bool?

    enum CodingKeys: String, CodingKey {
        case status
        case clientPermissionsGranted = "client_permissions_granted"
        case pending
    }
}
