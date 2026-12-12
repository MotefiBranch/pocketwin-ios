import Foundation
import ZIPFoundation

enum LibraryImportError: LocalizedError {
    case invalidArchive
    case noExecutableFound
    case fileCopyFailed(String)

    var errorDescription: String? {
        switch self {
        case .invalidArchive:
            return "The selected archive could not be opened."
        case .noExecutableFound:
            return "No runnable .exe file was found inside the imported game."
        case .fileCopyFailed(let reason):
            return "Failed to import game files: \(reason)"
        }
    }
}

struct DiscoveredGameBinary: Equatable {
    let exeRelativePath: String
    let engineType: GameEngineType
}

@MainActor
final class GameLibraryStore: ObservableObject {
    @Published private(set) var games: [GameEntry] = []
    @Published private(set) var hasBaseImage: Bool = false

    let rootDirectory: URL
    let gamesDirectory: URL
    let sharedDirectory: URL
    let systemDirectory: URL
    private let metadataURL: URL
    private let fileManager: FileManager

    init(rootDirectory: URL? = nil, fileManager: FileManager = .default) {
        self.fileManager = fileManager
        let base = rootDirectory ?? fileManager.urls(for: .documentDirectory, in: .userDomainMask)[0]
        self.rootDirectory = base
        self.gamesDirectory = base.appendingPathComponent("Games", isDirectory: true)
        self.sharedDirectory = base.appendingPathComponent("Shared", isDirectory: true)
        self.systemDirectory = base.appendingPathComponent("System", isDirectory: true)
        self.metadataURL = base.appendingPathComponent("library.json")

        ensureDirectories()
        loadMetadata()
        rescanDroppedFolders()
        refreshSystemImageStatus()
    }

    var baseImageURL: URL {
        systemDirectory.appendingPathComponent("pocketwin-base.qcow2")
    }

    func ensureDirectories() {
        for dir in [gamesDirectory, sharedDirectory, systemDirectory] {
            try? fileManager.createDirectory(at: dir, withIntermediateDirectories: true)
        }
    }

    func refreshSystemImageStatus() {
        hasBaseImage = fileManager.fileExists(atPath: baseImageURL.path)
    }

    func loadMetadata() {
        guard let data = try? Data(contentsOf: metadataURL),
              let decoded = try? JSONDecoder().decode([GameEntry].self, from: data) else {
            games = []
            return
        }
        games = decoded.filter {
            fileManager.fileExists(atPath: gamesDirectory.appendingPathComponent($0.folderName).path)
        }
    }

    func saveMetadata() {
        guard let data = try? JSONEncoder().encode(games) else { return }
        try? data.write(to: metadataURL, options: .atomic)
    }

    func rescanDroppedFolders() {
        guard let children = try? fileManager.contentsOfDirectory(
            at: gamesDirectory,
            includingPropertiesForKeys: [.isDirectoryKey],
            options: [.skipsHiddenFiles]
        ) else { return }

        let knownFolders = Set(games.map(\.folderName))
        var changed = false

        for folder in children {
            let isDir = (try? folder.resourceValues(forKeys: [.isDirectoryKey]).isDirectory) ?? false
            guard isDir else { continue }
            let folderName = folder.lastPathComponent
            guard !knownFolders.contains(folderName) else { continue }

            if let binary = Self.detectPrimaryExecutable(in: folder, fileManager: fileManager) {
                let entry = GameEntry(
                    title: folderName,
                    folderName: folderName,
                    exeRelativePath: binary.exeRelativePath,
                    engineType: binary.engineType
                )
                games.append(entry)
                changed = true
            }
        }

        if changed {
            saveMetadata()
        }
    }

    @discardableResult
    func importItem(from sourceURL: URL) throws -> GameEntry {
        let accessed = sourceURL.startAccessingSecurityScopedResource()
        defer {
            if accessed { sourceURL.stopAccessingSecurityScopedResource() }
        }

        let rawTitle = sourceURL.deletingPathExtension().lastPathComponent
        let sanitizedFolder = Self.uniqueFolderName(base: rawTitle, in: gamesDirectory, fileManager: fileManager)
        let destFolder = gamesDirectory.appendingPathComponent(sanitizedFolder, isDirectory: true)
        try fileManager.createDirectory(at: destFolder, withIntermediateDirectories: true)

        do {
            if sourceURL.pathExtension.lowercased() == "zip" {
                try fileManager.unzipItem(at: sourceURL, to: destFolder)
                Self.flattenSingleTopDirectoryIfNeeded(at: destFolder, fileManager: fileManager)
            } else {
                let contents = try fileManager.contentsOfDirectory(at: sourceURL, includingPropertiesForKeys: nil)
                for item in contents {
                    let target = destFolder.appendingPathComponent(item.lastPathComponent)
                    try fileManager.copyItem(at: item, to: target)
                }
            }
        } catch {
            try? fileManager.removeItem(at: destFolder)
            throw LibraryImportError.fileCopyFailed(error.localizedDescription)
        }

        guard let discovered = Self.detectPrimaryExecutable(in: destFolder, fileManager: fileManager) else {
            try? fileManager.removeItem(at: destFolder)
            throw LibraryImportError.noExecutableFound
        }

        let entry = GameEntry(
            title: rawTitle,
            folderName: sanitizedFolder,
            exeRelativePath: discovered.exeRelativePath,
            engineType: discovered.engineType
        )
        games.insert(entry, at: 0)
        saveMetadata()
        return entry
    }

    func updateGame(_ updated: GameEntry) {
        guard let idx = games.firstIndex(where: { $0.id == updated.id }) else { return }
        games[idx] = updated
        saveMetadata()
    }

    func markPlayed(_ gameID: UUID) {
        guard let idx = games.firstIndex(where: { $0.id == gameID }) else { return }
        games[idx].lastPlayedAt = Date()
        saveMetadata()
    }

    func deleteGame(_ game: GameEntry) {
        let folder = gamesDirectory.appendingPathComponent(game.folderName, isDirectory: true)
        try? fileManager.removeItem(at: folder)
        games.removeAll { $0.id == game.id }
        saveMetadata()
    }

    func folderURL(for game: GameEntry) -> URL {
        gamesDirectory.appendingPathComponent(game.folderName, isDirectory: true)
    }

    func importBaseImage(from url: URL) throws {
        let accessed = url.startAccessingSecurityScopedResource()
        defer {
            if accessed { url.stopAccessingSecurityScopedResource() }
        }
        if fileManager.fileExists(atPath: baseImageURL.path) {
            try fileManager.removeItem(at: baseImageURL)
        }
        try fileManager.copyItem(at: url, to: baseImageURL)
        refreshSystemImageStatus()
    }

    // MARK: - Discovery Heuristics

    static func detectPrimaryExecutable(
        in folder: URL,
        fileManager: FileManager = .default
    ) -> DiscoveredGameBinary? {
        guard let enumerator = fileManager.enumerator(
            at: folder,
            includingPropertiesForKeys: [.isRegularFileKey],
            options: [.skipsHiddenFiles]
        ) else { return nil }

        let ignoredNames: Set<String> = [
            "unitycrashhandler64.exe",
            "unitycrashhandler32.exe",
            "crashreport.exe",
            "unins000.exe",
            "dxsetup.exe"
        ]

        var hasUnityPlayer = false
        var candidates: [(relative: String, depth: Int, isUnityDataPeer: Bool)] = []
        let basePath = folder.standardizedFileURL.path

        for case let fileURL as URL in enumerator {
            let name = fileURL.lastPathComponent.lowercased()
            if name == "unityplayer.dll" {
                hasUnityPlayer = true
                continue
            }
            guard name.hasSuffix(".exe"), !ignoredNames.contains(name) else { continue }

            let fullPath = fileURL.standardizedFileURL.path
            let rel = fullPath.hasPrefix(basePath + "/")
                ? String(fullPath.dropFirst(basePath.count + 1))
                : fileURL.lastPathComponent

            let depth = rel.split(separator: "/").count
            let stem = fileURL.deletingPathExtension().lastPathComponent
            let dataFolder = fileURL.deletingLastPathComponent().appendingPathComponent("\(stem)_Data")
            let isUnityDataPeer = fileManager.fileExists(atPath: dataFolder.path)
            candidates.append((rel, depth, isUnityDataPeer))
        }

        let sorted = candidates.sorted { lhs, rhs in
            if lhs.isUnityDataPeer != rhs.isUnityDataPeer {
                return lhs.isUnityDataPeer && !rhs.isUnityDataPeer
            }
            if lhs.depth != rhs.depth {
                return lhs.depth < rhs.depth
            }
            return lhs.relative.localizedCaseInsensitiveCompare(rhs.relative) == .orderedAscending
        }

        guard let best = sorted.first else { return nil }
        let engine: GameEngineType = (hasUnityPlayer || best.isUnityDataPeer) ? .unity : .genericWin32
        return DiscoveredGameBinary(exeRelativePath: best.relative, engineType: engine)
    }

    private static func uniqueFolderName(base: String, in parent: URL, fileManager: FileManager) -> String {
        let cleaned = base.replacingOccurrences(of: "/", with: "_")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let candidateBase = cleaned.isEmpty ? "ImportedGame" : cleaned
        var candidate = candidateBase
        var counter = 2
        while fileManager.fileExists(atPath: parent.appendingPathComponent(candidate).path) {
            candidate = "\(candidateBase)-\(counter)"
            counter += 1
        }
        return candidate
    }

    private static func flattenSingleTopDirectoryIfNeeded(at folder: URL, fileManager: FileManager) {
        guard let items = try? fileManager.contentsOfDirectory(
            at: folder,
            includingPropertiesForKeys: [.isDirectoryKey],
            options: [.skipsHiddenFiles]
        ), items.count == 1 else { return }

        let only = items[0]
        let isDir = (try? only.resourceValues(forKeys: [.isDirectoryKey]).isDirectory) ?? false
        guard isDir, let nested = try? fileManager.contentsOfDirectory(at: only, includingPropertiesForKeys: nil) else {
            return
        }
        for item in nested {
            let dest = folder.appendingPathComponent(item.lastPathComponent)
            try? fileManager.moveItem(at: item, to: dest)
        }
        try? fileManager.removeItem(at: only)
    }
}
