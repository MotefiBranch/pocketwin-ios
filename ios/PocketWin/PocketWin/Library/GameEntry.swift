import Foundation

enum GameEngineType: String, Codable, CaseIterable {
    case unity = "Unity"
    case genericWin32 = "Win32"
    case console = "Console"
}

enum UnityRendererPreset: String, Codable, CaseIterable, Identifiable {
    case auto = "Default"
    case d3d11 = "DirectX 11 (-force-d3d11)"
    case glcore = "OpenGL Core (-force-glcore)"
    case d3d9 = "DirectX 9 (-force-d3d9)"

    var id: String { rawValue }

    var cliFlag: String {
        switch self {
        case .auto: return ""
        case .d3d11: return "-force-d3d11"
        case .glcore: return "-force-glcore"
        case .d3d9: return "-force-d3d9"
        }
    }
}

enum VirtualResolution: String, Codable, CaseIterable, Identifiable {
    case qhd540 = "960x540"
    case hd720 = "1280x720"
    case hd900 = "1600x900"

    var id: String { rawValue }

    var width: Int {
        switch self {
        case .qhd540: return 960
        case .hd720: return 1280
        case .hd900: return 1600
        }
    }

    var height: Int {
        switch self {
        case .qhd540: return 540
        case .hd720: return 720
        case .hd900: return 900
        }
    }
}

struct GameEntry: Codable, Identifiable, Hashable {
    var id: UUID
    var title: String
    var folderName: String
    var exeRelativePath: String
    var engineType: GameEngineType
    var rendererPreset: UnityRendererPreset
    var resolution: VirtualResolution
    var customArgs: String
    var memoryMB: Int
    var autoShutdown: Bool
    var debugShell: Bool
    var addedAt: Date
    var lastPlayedAt: Date?

    init(
        id: UUID = UUID(),
        title: String,
        folderName: String,
        exeRelativePath: String,
        engineType: GameEngineType = .unity,
        rendererPreset: UnityRendererPreset = .auto,
        resolution: VirtualResolution = .hd720,
        customArgs: String = "",
        memoryMB: Int = 3072,
        autoShutdown: Bool = true,
        debugShell: Bool = false,
        addedAt: Date = Date(),
        lastPlayedAt: Date? = nil
    ) {
        self.id = id
        self.title = title
        self.folderName = folderName
        self.exeRelativePath = exeRelativePath
        self.engineType = engineType
        self.rendererPreset = rendererPreset
        self.resolution = resolution
        self.customArgs = customArgs
        self.memoryMB = memoryMB
        self.autoShutdown = autoShutdown
        self.debugShell = debugShell
        self.addedAt = addedAt
        self.lastPlayedAt = lastPlayedAt
    }

    func effectiveLaunchArguments() -> String {
        var parts: [String] = []
        if engineType == .unity {
            parts.append("-screen-fullscreen 1")
            parts.append("-screen-width \(resolution.width)")
            parts.append("-screen-height \(resolution.height)")
            if !rendererPreset.cliFlag.isEmpty {
                parts.append(rendererPreset.cliFlag)
            }
        }
        let trimmed = customArgs.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmed.isEmpty {
            parts.append(trimmed)
        }
        return parts.joined(separator: " ")
    }
}
