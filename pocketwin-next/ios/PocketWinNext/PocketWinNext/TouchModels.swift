import Combine
import Foundation
import SwiftUI
import UniformTypeIdentifiers

// MARK: - Key naming helpers

extension VirtualKeys {
    static func vk(named raw: String) -> UInt16? {
        let token = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !token.isEmpty else { return nil }
        if let number = UInt16(token), (1...254).contains(number) {
            return number
        }
        if token.lowercased().hasPrefix("0x"),
           let number = UInt16(token.dropFirst(2), radix: 16),
           (1...254).contains(number) {
            return number
        }
        let upper = token.uppercased()
        switch upper {
        case "SPACE": return 0x20
        case "SHIFT": return 0x10
        case "CTRL", "CONTROL": return 0x11
        case "ALT": return 0x12
        case "TAB": return 0x09
        case "ESC", "ESCAPE": return 0x1B
        case "ENTER", "RETURN": return 0x0D
        case "BACKSPACE": return 0x08
        case "UP": return 0x26
        case "DOWN": return 0x28
        case "LEFT": return 0x25
        case "RIGHT": return 0x27
        default: break
        }
        if token.count == 1, let character = token.first, let vk = vk(for: character) {
            return vk
        }
        if upper.hasPrefix("F"), let number = Int(upper.dropFirst()), (1...12).contains(number) {
            return UInt16(0x70 + number - 1)
        }
        return nil
    }

    static func name(for vk: UInt16) -> String {
        switch vk {
        case 0x20: return "Space"
        case 0x10: return "Shift"
        case 0x11: return "Ctrl"
        case 0x12: return "Alt"
        case 0x09: return "Tab"
        case 0x1B: return "Esc"
        case 0x0D: return "Enter"
        case 0x08: return "Backspace"
        case 0x26: return "Up"
        case 0x28: return "Down"
        case 0x25: return "Left"
        case 0x27: return "Right"
        default:
            if (65...90).contains(vk) || (48...57).contains(vk),
               let scalar = UnicodeScalar(Int(vk)) {
                return String(Character(scalar))
            }
            if (0x70...0x7B).contains(vk) {
                return "F\(vk - 0x70 + 1)"
            }
            return "Key\(vk)"
        }
    }

    static func parseKeyList(_ text: String) -> [UInt16]? {
        let tokens = text
            .split(whereSeparator: { $0 == "," || $0 == "+" || $0 == ";" })
            .map { String($0) }
        guard !tokens.isEmpty else { return nil }
        var result: [UInt16] = []
        for token in tokens {
            guard let vk = vk(named: token) else { return nil }
            if !result.contains(vk) {
                result.append(vk)
            }
        }
        return result.isEmpty ? nil : result
    }

    static func displayList(_ keys: [UInt16]) -> String {
        keys.map { name(for: $0) }.joined(separator: ",")
    }
}

// MARK: - Profile model

enum TouchWidgetKind: String, Codable, CaseIterable, Identifiable {
    case key
    case chord
    case mouseButton
    case wheel
    case dpad
    case joystick
    case trackpad

    var id: String { rawValue }

    var title: String {
        switch self {
        case .key: return "Key"
        case .chord: return "Chord"
        case .mouseButton: return "Mouse button"
        case .wheel: return "Wheel"
        case .dpad: return "D-pad"
        case .joystick: return "Joystick"
        case .trackpad: return "Trackpad"
        }
    }

    var systemImage: String {
        switch self {
        case .key: return "keyboard"
        case .chord: return "command"
        case .mouseButton: return "cursorarrow.click"
        case .wheel: return "scroll"
        case .dpad: return "dpad"
        case .joystick: return "dpad.fill"
        case .trackpad: return "hand.draw"
        }
    }
}

struct TouchWidget: Codable, Identifiable, Equatable {
    var id: UUID
    var kind: TouchWidgetKind
    var label: String
    var keys: [UInt16]
    var button: Int?
    var wheelDelta: Int?
    /// Normalised to the full screen: x/y is the top-left corner, width/height
    /// are fractions of the screen dimensions.
    var x: Double
    var y: Double
    var width: Double
    var height: Double
    var opacity: Double

    init(
        id: UUID = UUID(),
        kind: TouchWidgetKind,
        label: String,
        keys: [UInt16] = [],
        button: Int? = nil,
        wheelDelta: Int? = nil,
        x: Double,
        y: Double,
        width: Double,
        height: Double,
        opacity: Double = 0.7
    ) {
        self.id = id
        self.kind = kind
        self.label = label
        self.keys = keys
        self.button = button
        self.wheelDelta = wheelDelta
        self.x = x
        self.y = y
        self.width = width
        self.height = height
        self.opacity = opacity
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        id = try container.decodeIfPresent(UUID.self, forKey: .id) ?? UUID()
        kind = try container.decode(TouchWidgetKind.self, forKey: .kind)
        label = try container.decodeIfPresent(String.self, forKey: .label) ?? kind.title
        keys = try container.decodeIfPresent([UInt16].self, forKey: .keys) ?? []
        button = try container.decodeIfPresent(Int.self, forKey: .button)
        wheelDelta = try container.decodeIfPresent(Int.self, forKey: .wheelDelta)
        x = try container.decodeIfPresent(Double.self, forKey: .x) ?? 0.4
        y = try container.decodeIfPresent(Double.self, forKey: .y) ?? 0.55
        width = try container.decodeIfPresent(Double.self, forKey: .width) ?? 0.14
        height = try container.decodeIfPresent(Double.self, forKey: .height) ?? 0.12
        opacity = try container.decodeIfPresent(Double.self, forKey: .opacity) ?? 0.7
    }

    func clamped() -> TouchWidget {
        var result = self
        result.width = min(1, max(0.04, width))
        result.height = min(1, max(0.04, height))
        result.x = min(1 - result.width, max(0, x))
        result.y = min(1 - result.height, max(0, y))
        result.opacity = min(1, max(0.15, opacity))
        if let button = result.button {
            result.button = button == 1 ? 1 : 0
        }
        if let delta = result.wheelDelta {
            result.wheelDelta = min(1200, max(-1200, delta))
        }
        return result
    }

    var effectiveButton: Int { button == 1 ? 1 : 0 }
    var effectiveWheelDelta: Int { (wheelDelta ?? 120) == 0 ? 120 : (wheelDelta ?? 120) }

    var effectiveKeys: [UInt16] {
        switch kind {
        case .key:
            return Array(keys.prefix(1))
        case .chord:
            return Array(keys.prefix(4))
        case .dpad, .joystick:
            let fallback: [UInt16] = [VirtualKeys.w, VirtualKeys.a, VirtualKeys.s, VirtualKeys.d]
            if keys.count == 4 {
                return keys
            }
            return fallback
        default:
            return []
        }
    }

    func moved(toX newX: Double, y newY: Double) -> TouchWidget {
        var copy = self
        copy.x = newX
        copy.y = newY
        return copy.clamped()
    }

    func resized(toWidth newWidth: Double, height newHeight: Double) -> TouchWidget {
        var copy = self
        copy.width = newWidth
        copy.height = newHeight
        return copy.clamped()
    }

    static func make(kind: TouchWidgetKind, index: Int) -> TouchWidget {
        let offset = Double(index % 4) * 0.045
        switch kind {
        case .key:
            return TouchWidget(
                kind: .key, label: "E", keys: [VirtualKeys.e],
                x: 0.38 + offset, y: 0.54 + offset, width: 0.11, height: 0.12
            )
        case .chord:
            return TouchWidget(
                kind: .chord, label: "Shift+W", keys: [VirtualKeys.shift, VirtualKeys.w],
                x: 0.38 + offset, y: 0.54 + offset, width: 0.15, height: 0.12
            )
        case .mouseButton:
            return TouchWidget(
                kind: .mouseButton, label: "MOUSE", button: 0,
                x: 0.76 + offset * 0.5, y: 0.68 + offset, width: 0.16, height: 0.12
            )
        case .wheel:
            return TouchWidget(
                kind: .wheel, label: "WHEEL", wheelDelta: 120,
                x: 0.60 + offset * 0.4, y: 0.52 + offset * 0.5, width: 0.13, height: 0.10
            )
        case .dpad:
            return TouchWidget(
                kind: .dpad, label: "D-PAD",
                keys: [VirtualKeys.w, VirtualKeys.a, VirtualKeys.s, VirtualKeys.d],
                x: 0.06 + offset * 0.4, y: 0.62 + offset * 0.3, width: 0.28, height: 0.26
            )
        case .joystick:
            return TouchWidget(
                kind: .joystick, label: "STICK",
                keys: [VirtualKeys.w, VirtualKeys.a, VirtualKeys.s, VirtualKeys.d],
                x: 0.06 + offset * 0.4, y: 0.62 + offset * 0.3, width: 0.28, height: 0.26
            )
        case .trackpad:
            return TouchWidget(
                kind: .trackpad, label: "LOOK",
                x: 0.50 + offset, y: 0.54 + offset * 0.5, width: 0.24, height: 0.26, opacity: 0.45
            )
        }
    }
}

/// How touches on the game image (outside widgets) drive the PC mouse,
/// modelled after VoidLink's touch modes.
enum TouchSurfaceMode: String, Codable, CaseIterable, Identifiable {
    /// Default. Every touch moves the cursor relatively from where it was,
    /// like a laptop trackpad, anywhere on the screen (letterbox bars too):
    /// tap = left click at the pointer, double-tap-drag = left hold,
    /// two-finger tap = right click, two-finger drag = right-button look.
    /// The pointer never jumps to the finger.
    case trackpad
    /// Tap = click at the finger, stationary press = absolute button hold,
    /// drag = relative pointer movement so look/rotate does not snap. Two
    /// fingers hold the right button and move relative.
    case hybrid
    /// Direct 1:1 touchscreen: every touch warps to the finger and drags with
    /// the left button held. No right-drag gesture (use LOOK or right widget).
    case direct

    /// Mode used for new profiles, presets, and profiles saved before touch
    /// modes existed.
    static let defaultMode: TouchSurfaceMode = .trackpad

    var id: String { rawValue }

    var title: String {
        switch self {
        case .hybrid: return "Touchscreen + look"
        case .trackpad: return "Touchpad"
        case .direct: return "Direct touchscreen"
        }
    }

    var detail: String {
        switch self {
        case .hybrid:
            return "Tap clicks at the finger; drags move from the previous pointer position without jumping; a long press (0.35 s) holds left at the finger; two-finger drag holds right-click (spin/look)."
        case .trackpad:
            return "Drag anywhere on screen to move the pointer from where it was (nothing jumps to the finger). A clean tap moves the pointer to your finger and clicks there; double-tap-drag holds left from the finger; two-finger tap right-clicks at the fingers; two-finger drag holds right-button look from the current pointer."
        case .direct:
            return "Touchscreen: cursor lands at the finger and drags left-click. No relative look; use a LOOK touchpad or RIGHT button for camera rotation."
        }
    }
}

enum TouchStyle {
    /// Pointer gain for touchpad drags, matching VoidLink's Relative Touch
    /// mode (4.3605 px of PC pointer movement per point of finger travel).
    static let trackpadSensitivity: CGFloat = 4.3605
    /// Hybrid drags move the pointer from its previous place for no-snap look.
    static let hybridSensitivity: CGFloat = 1.6

    static func dragThreshold(for mode: TouchSurfaceMode) -> CGFloat {
        switch mode {
        case .hybrid: return 10
        case .trackpad: return 6
        case .direct: return 10
        }
    }

    static func dragSensitivity(for mode: TouchSurfaceMode) -> CGFloat {
        switch mode {
        case .hybrid: return hybridSensitivity
        case .trackpad: return trackpadSensitivity
        case .direct: return 1.0
        }
    }

    /// Whether a touch at `point` should drive the pointer surface. Touchpad
    /// mode is relative and accepts touches over the whole screen, including
    /// the letterbox bars, so the pointer can be moved and clicked from
    /// anywhere; touchscreen modes only map touches on the aspect-fit game
    /// rectangle because there is no game pixel under the bars.
    static func acceptsSurfaceTouch(
        at point: CGPoint,
        in size: CGSize,
        aspect: CGFloat,
        mode: TouchSurfaceMode
    ) -> Bool {
        if mode == .trackpad { return true }
        return VideoFit.normalized(point, in: size, aspect: aspect) != nil
    }
}

struct TouchProfile: Codable, Identifiable, Equatable {
    /// Bump when a schema change needs older saves migrated. Version 1
    /// profiles predate the Touchpad default (or saved the earliest hybrid
    /// default), so they are migrated to Touchpad on decode.
    static let currentVersion = 2

    var id: UUID
    var name: String
    var version: Int
    var updatedAt: String
    var widgets: [TouchWidget]
    /// Touch handling for the game image outside widgets. Legacy v1 profiles
    /// migrate to `.trackpad`, the same pointer behaviour VoidLink calls
    /// Touchpad / Relative Touch.
    var surfaceMode: TouchSurfaceMode

    init(
        id: UUID = UUID(),
        name: String,
        version: Int = TouchProfile.currentVersion,
        updatedAt: String = TouchProfile.now(),
        widgets: [TouchWidget],
        surfaceMode: TouchSurfaceMode = .defaultMode
    ) {
        self.id = id
        self.name = name
        self.version = version
        self.updatedAt = updatedAt
        self.widgets = widgets
        self.surfaceMode = surfaceMode
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        let savedVersion = try container.decodeIfPresent(Int.self, forKey: .version) ?? 1
        id = try container.decodeIfPresent(UUID.self, forKey: .id) ?? UUID()
        name = try container.decodeIfPresent(String.self, forKey: .name) ?? "Imported profile"
        version = max(TouchProfile.currentVersion, savedVersion)
        updatedAt = try container.decodeIfPresent(String.self, forKey: .updatedAt) ?? TouchProfile.now()
        widgets = try container.decodeIfPresent([TouchWidget].self, forKey: .widgets) ?? []
        // Decode the raw string rather than the enum so an unknown future
        // mode falls back to the default instead of throwing.
        let savedModeName = try container.decodeIfPresent(String.self, forKey: .surfaceMode)
        let savedMode = savedModeName.flatMap(TouchSurfaceMode.init(rawValue:))
        if savedVersion < TouchProfile.currentVersion {
            // Pre-Touchpad saves did not have a mode (or had the old hybrid
            // default saved explicitly); migrate them to Touchpad.
            surfaceMode = .defaultMode
        } else {
            surfaceMode = savedMode ?? .defaultMode
        }
    }

    static func now() -> String {
        ISO8601DateFormatter().string(from: Date())
    }

    static func standardPreset() -> TouchProfile {
        TouchProfile(
            name: "Standard",
            widgets: [
                TouchWidget(
                    kind: .dpad, label: "D-PAD",
                    keys: [VirtualKeys.w, VirtualKeys.a, VirtualKeys.s, VirtualKeys.d],
                    x: 0.05, y: 0.62, width: 0.28, height: 0.27, opacity: 0.75
                ),
                TouchWidget(
                    kind: .key, label: "E", keys: [VirtualKeys.e],
                    x: 0.36, y: 0.70, width: 0.11, height: 0.12, opacity: 0.75
                ),
                TouchWidget(
                    kind: .mouseButton, label: "LEFT", button: 0,
                    x: 0.80, y: 0.80, width: 0.17, height: 0.13, opacity: 0.75
                ),
                TouchWidget(
                    kind: .mouseButton, label: "RIGHT", button: 1,
                    x: 0.62, y: 0.80, width: 0.17, height: 0.13, opacity: 0.75
                ),
                TouchWidget(
                    kind: .wheel, label: "WHEEL +", wheelDelta: 120,
                    x: 0.62, y: 0.62, width: 0.12, height: 0.10, opacity: 0.7
                ),
                TouchWidget(
                    kind: .wheel, label: "WHEEL -", wheelDelta: -120,
                    x: 0.75, y: 0.62, width: 0.12, height: 0.10, opacity: 0.7
                ),
                TouchWidget(
                    kind: .trackpad, label: "LOOK",
                    x: 0.50, y: 0.50, width: 0.28, height: 0.28, opacity: 0.4
                ),
            ]
        )
    }

    static func postNutCalamityPreset() -> TouchProfile {
        var profile = standardPreset()
        profile.name = "Post Nut Calamity"
        profile.widgets.append(
            TouchWidget(
                kind: .key, label: "Q", keys: [VirtualKeys.q],
                x: 0.36, y: 0.55, width: 0.10, height: 0.11, opacity: 0.75
            )
        )
        profile.widgets.append(
            TouchWidget(
                kind: .key, label: "F", keys: [VirtualKeys.f],
                x: 0.47, y: 0.70, width: 0.10, height: 0.12, opacity: 0.75
            )
        )
        profile.widgets.append(
            TouchWidget(
                kind: .chord, label: "RUN", keys: [VirtualKeys.shift, VirtualKeys.w],
                x: 0.47, y: 0.55, width: 0.14, height: 0.11, opacity: 0.75
            )
        )
        return profile
    }

    static func preset(for game: CatalogGame) -> TouchProfile {
        let haystack = "\(game.title) \(game.folderName)".lowercased()
        if haystack.contains("post nut calamity") {
            return postNutCalamityPreset()
        }
        return standardPreset()
    }

    func sanitized() -> TouchProfile {
        var result = self
        result.version = max(TouchProfile.currentVersion, version)
        if result.name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            result.name = "Imported profile"
        }
        var seen = Set<UUID>()
        result.widgets = widgets.prefix(80).map { widget in
            var copy = widget.clamped()
            if copy.label.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                copy.label = copy.kind.title
            }
            if seen.contains(copy.id) {
                copy.id = UUID()
            }
            seen.insert(copy.id)
            return copy
        }
        return result
    }

    func exportData() throws -> Data {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        return try encoder.encode(sanitized())
    }

    static func decode(_ data: Data) throws -> TouchProfile {
        let decoder = JSONDecoder()
        let decoded = try decoder.decode(TouchProfile.self, from: data)
        return decoded.sanitized()
    }

    mutating func touch() {
        updatedAt = TouchProfile.now()
    }
}

// MARK: - Store and editor state

struct TouchProfileStore {
    let directory: URL

    init(directory: URL? = nil) {
        if let directory {
            self.directory = directory
        } else {
            let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
                ?? URL(fileURLWithPath: NSTemporaryDirectory(), isDirectory: true)
            self.directory = base
                .appendingPathComponent("PocketWinNext", isDirectory: true)
                .appendingPathComponent("Profiles", isDirectory: true)
        }
    }

    static func fileName(for gameID: String) -> String {
        let mapped = gameID.map { character -> Character in
            if character.isLetter || character.isNumber || character == "-" || character == "_" {
                return character
            }
            return "_"
        }
        let cleaned = String(mapped)
        return (cleaned.isEmpty ? "game" : cleaned) + ".json"
    }

    func url(for gameID: String) -> URL {
        directory.appendingPathComponent(Self.fileName(for: gameID), isDirectory: false)
    }

    func load(gameID: String) -> TouchProfile? {
        guard let data = try? Data(contentsOf: url(for: gameID)) else { return nil }
        return try? TouchProfile.decode(data)
    }

    func save(_ profile: TouchProfile, for gameID: String) throws {
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let data = try profile.exportData()
        try data.write(to: url(for: gameID), options: .atomic)
    }

    func delete(gameID: String) throws {
        let target = url(for: gameID)
        if FileManager.default.fileExists(atPath: target.path) {
            try FileManager.default.removeItem(at: target)
        }
    }
}

enum TouchPresetError: LocalizedError {
    case emptyName

    var errorDescription: String? {
        switch self {
        case .emptyName: return "Enter a name for the preset."
        }
    }
}

/// User-created presets saved as individual JSON files so the current layout
/// can be named, reused on other games, updated and removed later.
struct TouchPresetStore {
    let directory: URL

    init(directory: URL? = nil) {
        if let directory {
            self.directory = directory
        } else {
            let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
                ?? URL(fileURLWithPath: NSTemporaryDirectory(), isDirectory: true)
            self.directory = base
                .appendingPathComponent("PocketWinNext", isDirectory: true)
                .appendingPathComponent("Presets", isDirectory: true)
        }
    }

    private func url(for id: UUID) -> URL {
        directory.appendingPathComponent(id.uuidString.lowercased() + ".json", isDirectory: false)
    }

    func loadAll() -> [TouchProfile] {
        guard let urls = try? FileManager.default.contentsOfDirectory(
            at: directory,
            includingPropertiesForKeys: nil,
            options: [.skipsHiddenFiles]
        ) else {
            return []
        }
        var presets: [TouchProfile] = []
        for url in urls where url.pathExtension.lowercased() == "json" {
            guard let data = try? Data(contentsOf: url),
                  let preset = try? TouchProfile.decode(data) else { continue }
            presets.append(preset)
        }
        return presets.sorted {
            let order = $0.name.localizedCaseInsensitiveCompare($1.name)
            if order == .orderedSame {
                return $0.id.uuidString < $1.id.uuidString
            }
            return order == .orderedAscending
        }
    }

    /// Save a snapshot of the current layout under a user-chosen name.
    /// Saving under an existing name (case-insensitive) updates that preset.
    @discardableResult
    func save(_ profile: TouchProfile, named rawName: String) throws -> TouchProfile {
        let name = rawName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty else { throw TouchPresetError.emptyName }
        let existing = loadAll().first {
            $0.name.compare(name, options: .caseInsensitive) == .orderedSame
        }
        var copy = profile
        copy.id = existing?.id ?? UUID()
        copy.name = name
        copy.touch()
        copy = copy.sanitized()
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let data = try copy.exportData()
        try data.write(to: url(for: copy.id), options: .atomic)
        return copy
    }

    func delete(_ preset: TouchProfile) throws {
        let target = url(for: preset.id)
        if FileManager.default.fileExists(atPath: target.path) {
            try FileManager.default.removeItem(at: target)
        }
    }
}

final class TouchProfileEditor: ObservableObject {
    @Published var profile: TouchProfile
    @Published private(set) var canUndo: Bool = false
    private var undoStack: [TouchProfile] = []
    private let undoLimit: Int

    init(profile: TouchProfile, undoLimit: Int = 40) {
        self.profile = profile
        self.undoLimit = max(1, undoLimit)
    }

    func pushUndo() {
        undoStack.append(profile)
        if undoStack.count > undoLimit {
            undoStack.removeFirst(undoStack.count - undoLimit)
        }
        canUndo = !undoStack.isEmpty
    }

    func undo() {
        guard let previous = undoStack.popLast() else { return }
        profile = previous
        canUndo = !undoStack.isEmpty
    }

    func replace(with newProfile: TouchProfile, undoable: Bool = true) {
        if undoable {
            pushUndo()
        }
        var copy = newProfile.sanitized()
        copy.touch()
        profile = copy
    }

    func applyPreset(_ preset: TouchProfile) {
        replace(with: preset)
    }

    @discardableResult
    func addWidget(_ kind: TouchWidgetKind) -> UUID {
        pushUndo()
        let widget = TouchWidget.make(kind: kind, index: profile.widgets.count)
        profile.widgets.append(widget)
        profile.touch()
        return widget.id
    }

    func removeWidget(id: UUID) {
        guard profile.widgets.contains(where: { $0.id == id }) else { return }
        pushUndo()
        profile.widgets.removeAll { $0.id == id }
        profile.touch()
    }

    func widget(id: UUID) -> TouchWidget? {
        profile.widgets.first { $0.id == id }
    }

    func liveUpdateWidget(id: UUID, _ change: (inout TouchWidget) -> Void) {
        guard let index = profile.widgets.firstIndex(where: { $0.id == id }) else { return }
        var widget = profile.widgets[index]
        change(&widget)
        profile.widgets[index] = widget.clamped()
        profile.touch()
    }

    func updateWidget(id: UUID, undoable: Bool = true, _ change: (inout TouchWidget) -> Void) {
        guard let index = profile.widgets.firstIndex(where: { $0.id == id }) else { return }
        if undoable {
            pushUndo()
        }
        var widget = profile.widgets[index]
        change(&widget)
        profile.widgets[index] = widget.clamped()
        profile.touch()
    }

    func clearWidgets() {
        guard !profile.widgets.isEmpty else { return }
        pushUndo()
        profile.widgets.removeAll()
        profile.touch()
    }

    func setSurfaceMode(_ mode: TouchSurfaceMode) {
        guard profile.surfaceMode != mode else { return }
        pushUndo()
        profile.surfaceMode = mode
        profile.touch()
    }
}

struct TouchProfileDocument: FileDocument {
    static var readableContentTypes: [UTType] { [.json] }
    static var writableContentTypes: [UTType] { [.json] }

    var profile: TouchProfile

    init(profile: TouchProfile) {
        self.profile = profile
    }

    init(configuration: ReadConfiguration) throws {
        guard let data = configuration.file.regularFileContents else {
            throw CocoaError(.fileReadCorruptFile)
        }
        profile = try TouchProfile.decode(data)
    }

    func fileWrapper(configuration: WriteConfiguration) throws -> FileWrapper {
        FileWrapper(regularFileWithContents: try profile.exportData())
    }
}

// MARK: - Input actions passed to widgets

struct TouchInputActions {
    var keyDown: (UInt16) -> Void
    var keyUp: (UInt16) -> Void
    var mouseDown: (Int) -> Void
    var mouseUp: (Int) -> Void
    var wheel: (Int) -> Void
    var relativeMove: (Int, Int) -> Void
    var click: (Int) -> Void
}
