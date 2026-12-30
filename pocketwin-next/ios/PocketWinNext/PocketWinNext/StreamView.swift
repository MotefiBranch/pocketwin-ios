import SwiftUI
import UIKit
import UniformTypeIdentifiers

enum VirtualKeys {
    static let escape: UInt16 = 0x1B
    static let tab: UInt16 = 0x09
    static let enter: UInt16 = 0x0D
    static let space: UInt16 = 0x20
    static let backspace: UInt16 = 0x08
    static let shift: UInt16 = 0x10
    static let w: UInt16 = 0x57
    static let a: UInt16 = 0x41
    static let s: UInt16 = 0x53
    static let d: UInt16 = 0x44
    static let e: UInt16 = 0x45
    static let f: UInt16 = 0x46
    static let q: UInt16 = 0x51
    static let r: UInt16 = 0x52

    static func vk(for character: Character) -> UInt16? {
        let upper = String(character).uppercased()
        guard let scalar = upper.unicodeScalars.first, scalar.isASCII else { return nil }
        let value = scalar.value
        if value >= 65 && value <= 90 { return UInt16(value) }
        if value >= 48 && value <= 57 { return UInt16(value) }
        switch character {
        case " ": return space
        case "\n": return enter
        default: return nil
        }
    }
}

struct StreamView: View {
    @Environment(\.dismiss) private var dismiss
    let game: CatalogGame
    let endpoint: StreamEndpoint

    @StateObject private var stream = StreamSession()
    @StateObject private var editor: TouchProfileEditor
    private let profileStore: TouchProfileStore
    private let presetStore: TouchPresetStore
    @State private var savedPresets: [TouchProfile]
    @State private var showSavePresetPrompt = false
    @State private var presetNameDraft = ""
    @State private var lastCursor = CGPoint(x: 0.5, y: 0.5)
    @State private var keyboardText = ""
    @State private var lastTypedCount = 0
    @State private var showKeyboard = false
    @FocusState private var keyboardFocused: Bool
    @State private var editingProfile = false
    @State private var selectedWidgetID: UUID?
    @State private var showProfileImporter = false
    @State private var showProfileExporter = false
    @State private var exportDocument = TouchProfileDocument(profile: TouchProfile.standardPreset())
    @State private var profileAlert: String?
    @State private var uiHidden = false

    init(game: CatalogGame, endpoint: StreamEndpoint) {
        self.game = game
        self.endpoint = endpoint
        let store = TouchProfileStore()
        self.profileStore = store
        let presetStore = TouchPresetStore()
        self.presetStore = presetStore
        _savedPresets = State(initialValue: presetStore.loadAll())
        let initial = store.load(gameID: game.id) ?? TouchProfile.preset(for: game)
        _editor = StateObject(wrappedValue: TouchProfileEditor(profile: initial))
    }

    var body: some View {
        ZStack {
            Color.black.ignoresSafeArea()

            if let image = stream.image {
                GeometryReader { proxy in
                    let rect = VideoFit.rect(in: proxy.size, aspect: videoAspect)
                    Image(uiImage: image)
                        .resizable()
                        .interpolation(.medium)
                        .frame(width: rect.width, height: rect.height)
                        .position(x: rect.midX, y: rect.midY)
                }
                .ignoresSafeArea()
            }

            TouchSurfaceView(
                relative: false,
                videoAspect: videoAspect,
                surfaceMode: editor.profile.surfaceMode,
                onAbsoluteMove: { x, y in
                    lastCursor = CGPoint(x: x, y: y)
                    stream.movePointer(x: Double(x), y: Double(y))
                },
                onAbsoluteButton: { x, y, button, down in
                    lastCursor = CGPoint(x: x, y: y)
                    stream.clickPointer(x: Double(x), y: Double(y), button: button, down: down)
                },
                onRelativeMove: { dx, dy in
                    stream.moveRelative(dx: dx, dy: dy)
                },
                onRelativeButton: { button, down in
                    stream.sendMouse(["relative": true, "dx": 0, "dy": 0, "button": button, "down": down])
                }
            )
            .ignoresSafeArea()
            .allowsHitTesting(stream.canSendInput && !editingProfile)

            if stream.canSendInput {
                if editingProfile {
                    TouchEditorLayer(editor: editor, selectedID: $selectedWidgetID)
                        .ignoresSafeArea()
                } else if !uiHidden {
                    TouchControlsLayer(profile: editor.profile, input: inputActions)
                        .allowsHitTesting(true)
                }
            }

            if !stream.canSendInput {
                statusOverlay
            }

            if stream.canSendInput && uiHidden {
                hiddenRestoreControl
            }

            if !uiHidden {
                VStack(spacing: 0) {
                    topBar
                    if stream.canSendInput && editingProfile {
                        editorToolbar
                            .padding(.horizontal, 12)
                            .padding(.top, 8)
                        Spacer(minLength: 0)
                        editorInspector
                            .padding(.horizontal, 12)
                            .padding(.bottom, 10)
                    } else {
                        Spacer()
                        if stream.canSendInput {
                            if showKeyboard {
                                keyboardBar
                            }
                        }
                    }
                }
            }
        }
        .statusBarHidden()
        .persistentSystemOverlays(.hidden)
        .onChange(of: stream.canSendInput) { canSend in
            if !canSend { uiHidden = false }
        }
        .fileImporter(
            isPresented: $showProfileImporter,
            allowedContentTypes: [.json],
            allowsMultipleSelection: false
        ) { result in
            handleImport(result)
        }
        .fileExporter(
            isPresented: $showProfileExporter,
            document: exportDocument,
            contentType: .json,
            defaultFilename: "\(editor.profile.name) touch profile"
        ) { result in
            if case .failure(let error) = result,
               (error as NSError).code != NSUserCancelledError {
                profileAlert = "Could not export the profile: \(error.localizedDescription)"
            }
        }
        .alert(
            "Touch controls",
            isPresented: Binding(
                get: { profileAlert != nil },
                set: { if !$0 { profileAlert = nil } }
            ),
            presenting: profileAlert
        ) { _ in
            Button("OK", role: .cancel) { profileAlert = nil }
        } message: { message in
            Text(message)
        }
        .onAppear {
            stream.start(
                endpoint: endpoint,
                gameID: game.id,
                size: CGSize(width: 1280, height: 720),
                fps: 30,
                quality: 72
            )
        }
        .onDisappear {
            if editingProfile {
                saveProfile()
            }
            stream.disconnect()
        }
    }

    // MARK: - Overlays

    private var statusOverlay: some View {
        VStack(spacing: 18) {
            if case .failed(let message) = stream.state {
                Image(systemName: "wifi.exclamationmark")
                    .font(.system(size: 36, weight: .semibold))
                    .foregroundStyle(Color.pwAccent)
                Text("Stream unavailable")
                    .font(.title3.weight(.semibold))
                    .foregroundStyle(.white)
                Text(message)
                    .font(.subheadline)
                    .foregroundStyle(Color.pwMuted)
                    .multilineTextAlignment(.center)
                    .padding(.horizontal, 32)
                HStack(spacing: 12) {
                    Button("Close") { dismiss() }
                        .buttonStyle(SecondaryButtonStyle())
                    Button("Try again") { stream.retry() }
                        .buttonStyle(PrimaryButtonStyle())
                }
            } else if case .stopped(let message) = stream.state {
                Text(message)
                    .font(.headline)
                    .foregroundStyle(.white)
                HStack(spacing: 12) {
                    Button("Close") { dismiss() }
                        .buttonStyle(SecondaryButtonStyle())
                    Button("Reconnect") { stream.retry() }
                        .buttonStyle(PrimaryButtonStyle())
                }
            } else {
                ProgressView()
                    .controlSize(.large)
                    .tint(Color.pwAccent)
                Text(game.subtitle)
                    .font(.headline)
                    .foregroundStyle(.white)
                Text(stream.statusLine)
                    .font(.subheadline)
                    .foregroundStyle(Color.pwMuted)
                    .multilineTextAlignment(.center)
                    .padding(.horizontal, 32)
            }
        }
        .padding(24)
        .background(
            RoundedRectangle(cornerRadius: 22, style: .continuous)
                .fill(Color.pwCard.opacity(0.92))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 22, style: .continuous)
                .stroke(Color.pwStroke, lineWidth: 1)
        )
        .padding(24)
    }

    private var topBar: some View {
        HStack(spacing: 8) {
            Button {
                if editingProfile {
                    saveProfile()
                }
                stream.disconnect()
                dismiss()
            } label: {
                Image(systemName: "chevron.left")
                    .font(.body.weight(.bold))
                    .frame(width: 40, height: 36)
            }
            .accessibilityLabel("Back")

            VStack(alignment: .leading, spacing: 1) {
                Text(game.subtitle)
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(.white)
                    .lineLimit(1)
                Text(streamSummary)
                    .font(.caption2)
                    .foregroundStyle(Color.pwMuted)
                    .lineLimit(1)
            }

            Spacer(minLength: 6)

            if stream.canSendInput && !editingProfile {
                hudButton("keyboard", active: showKeyboard) {
                    showKeyboard.toggle()
                    if !showKeyboard { keyboardFocused = false }
                }
                hudButton("lock.fill", active: stream.inputLocked) {
                    // Release anything held before changing which desktop
                    // receives input, so no key/button sticks on the PC.
                    stream.releaseAllInputs()
                    stream.setInputLocked(!stream.inputLocked)
                }
                .accessibilityLabel(stream.inputLocked ? "Mouse and keyboard locked to game" : "Mouse and keyboard unlocked")
                hudButton("slider.horizontal.3", active: false) {
                    beginEditing()
                }
                .accessibilityLabel("Edit touch controls")
                hudButton("eye.slash", active: false) {
                    hideInterface()
                }
                .accessibilityLabel("Hide on-screen controls")

                Button {
                    stream.releaseAllInputs()
                } label: {
                    Text("RELEASE")
                        .font(.caption2.weight(.bold))
                        .padding(.horizontal, 10)
                        .frame(height: 36)
                }
                .accessibilityLabel("Release all held keys and mouse buttons")

                Button {
                    stream.stopGame()
                    dismiss()
                } label: {
                    Image(systemName: "stop.fill")
                        .font(.caption.weight(.bold))
                        .foregroundStyle(.white)
                        .frame(width: 40, height: 36)
                        .background(Color.red.opacity(0.75), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                }
                .accessibilityLabel("Stop game on the PC")
            } else if stream.canSendInput && editingProfile {
                Button {
                    finishEditing()
                } label: {
                    Text("Done")
                        .font(.footnote.weight(.bold))
                        .padding(.horizontal, 12)
                        .frame(height: 36)
                        .background(Color.pwAccent, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                }
                .accessibilityLabel("Finish editing touch controls")
            }
        }
        .foregroundStyle(.white)
        .padding(.horizontal, 10)
        .padding(.vertical, 6)
        .background(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .fill(Color.black.opacity(0.55))
        )
        .padding(.horizontal, 12)
        .padding(.top, 8)
    }

    /// Aspect ratio of the latest decoded frame; before the first frame the
    /// requested 1280x720 stream size applies.
    private var videoAspect: CGFloat {
        if let image = stream.image, image.size.height > 0 {
            return image.size.width / image.size.height
        }
        return 1280.0 / 720.0
    }

    private var hiddenRestoreControl: some View {
        GeometryReader { proxy in
            let buttonSize = CGSize(width: 36, height: 32)
            let center = VideoFit.restoreButtonCenter(
                in: proxy.size,
                aspect: videoAspect,
                buttonSize: buttonSize
            )
            Button {
                showInterface()
            } label: {
                Image(systemName: "eye")
                    .font(.footnote.weight(.bold))
                    .foregroundStyle(.white.opacity(0.92))
                    .frame(width: buttonSize.width, height: buttonSize.height)
                    .background(
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .fill(Color.black.opacity(0.32))
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .stroke(Color.white.opacity(0.22), lineWidth: 1)
                    )
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Show on-screen controls")
            .position(center)
        }
        .ignoresSafeArea()
    }

    private func hideInterface() {
        stream.releaseAllInputs()
        showKeyboard = false
        keyboardFocused = false
        withAnimation(.easeInOut(duration: 0.15)) {
            uiHidden = true
        }
    }

    private func showInterface() {
        withAnimation(.easeInOut(duration: 0.15)) {
            uiHidden = false
        }
    }

    private var streamSummary: String {
        switch stream.state {
        case .connecting: return "Connecting…"
        case .waiting: return stream.statusLine
        case .streaming:
            let info = stream.infoLine.isEmpty ? "" : " · \(stream.infoLine)"
            return "\(stream.fpsEstimate) fps\(info)"
        case .failed: return "Stream error"
        case .stopped: return "Stopped"
        case .idle: return "Idle"
        }
    }

    private func hudButton(_ systemName: String, active: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: systemName)
                .font(.caption.weight(.bold))
                .foregroundStyle(active ? Color.pwAccent : Color.white)
                .frame(width: 40, height: 36)
                .background(
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .fill(active ? Color.pwAccent.opacity(0.18) : Color.white.opacity(0.08))
                )
        }
    }

    private var keyboardBar: some View {
        HStack(spacing: 8) {
            TextField("Type on the PC…", text: $keyboardText)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .focused($keyboardFocused)
                .submitLabel(.send)
                .onSubmit { tapKey(VirtualKeys.enter) }
                .onChange(of: keyboardText) { newValue in
                    handleTypedText(newValue)
                }
                .padding(.horizontal, 12)
                .frame(height: 40)
                .background(Color.white.opacity(0.10), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                .foregroundStyle(.white)

            quickKey("Esc", vk: VirtualKeys.escape)
            quickKey("Tab", vk: VirtualKeys.tab)
            quickKey("↵", vk: VirtualKeys.enter)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .background(Color.black.opacity(0.72))
    }

    private func quickKey(_ title: String, vk: UInt16) -> some View {
        Button {
            tapKey(vk)
        } label: {
            Text(title)
                .font(.caption.weight(.semibold))
                .foregroundStyle(.white)
                .frame(minWidth: 44, minHeight: 40)
                .background(Color.white.opacity(0.12), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        }
    }

    // MARK: - Custom touch controls

    private var inputActions: TouchInputActions {
        TouchInputActions(
            keyDown: { vk in key(vk, true) },
            keyUp: { vk in key(vk, false) },
            mouseDown: { button in mouseButton(button, true) },
            mouseUp: { button in mouseButton(button, false) },
            wheel: { delta in stream.sendWheel(delta) },
            relativeMove: { dx, dy in stream.moveRelative(dx: dx, dy: dy) },
            click: { button in
                mouseButton(button, true)
                mouseButton(button, false)
            }
        )
    }

    private var editorToolbar: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                editorPill("arrow.uturn.backward", "Undo", disabled: !editor.canUndo) {
                    editor.undo()
                    if let id = selectedWidgetID, editor.widget(id: id) == nil {
                        selectedWidgetID = nil
                    }
                }
                Menu {
                    ForEach(TouchWidgetKind.allCases) { kind in
                        Button {
                            selectedWidgetID = editor.addWidget(kind)
                        } label: {
                            Label(kind.title, systemImage: kind.systemImage)
                        }
                    }
                } label: {
                    editorPillLabel("plus", "Add")
                }
                editorPill("bookmark.fill", "Save Preset") {
                    beginSavingPreset()
                }
                presetsMenu
                editorPill("square.and.arrow.up", "Export") {
                    exportDocument = TouchProfileDocument(profile: editor.profile)
                    showProfileExporter = true
                }
                editorPill("square.and.arrow.down", "Import") {
                    showProfileImporter = true
                }
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 7)
        .background(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .fill(Color.black.opacity(0.62))
        )
        .alert("Save Preset", isPresented: $showSavePresetPrompt) {
            TextField("Preset name", text: $presetNameDraft)
            Button("Save") {
                saveCurrentAsPreset(named: presetNameDraft)
            }
            .disabled(presetNameDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Saves a copy of this layout that you can load for any game from Presets.")
        }
    }

    private var presetsMenu: some View {
        Menu {
            presetsMenuContent
        } label: {
            editorPillLabel("square.stack.3d.up", "Presets")
        }
    }

    @ViewBuilder
    private var presetsMenuContent: some View {
        Button {
            beginSavingPreset()
        } label: {
            Label("Save Current as Preset…", systemImage: "bookmark.fill")
        }
        Divider()
        if savedPresets.isEmpty {
            Text("No saved presets yet")
        } else {
            Section("My Presets") {
                ForEach(savedPresets) { preset in
                    Button {
                        applyPreset(preset)
                    } label: {
                        Label(preset.name, systemImage: "bookmark")
                    }
                }
            }
            Menu {
                ForEach(savedPresets) { preset in
                    Button(role: .destructive) {
                        deleteSavedPreset(preset)
                    } label: {
                        Label(preset.name, systemImage: "trash")
                    }
                }
            } label: {
                Label("Delete Saved Preset", systemImage: "trash")
            }
        }
        Divider()
        Section("Built-in") {
            Button {
                applyPreset(TouchProfile.postNutCalamityPreset())
            } label: {
                Label("Post Nut Calamity", systemImage: "gamecontroller")
            }
            Button {
                applyPreset(TouchProfile.standardPreset())
            } label: {
                Label("Standard", systemImage: "gamecontroller")
            }
            Button {
                applyPreset(TouchProfile.preset(for: game))
            } label: {
                Label("Reset to game preset", systemImage: "arrow.counterclockwise")
            }
        }
        Divider()
        Button(role: .destructive) {
            editor.clearWidgets()
            selectedWidgetID = nil
        } label: {
            Label("Clear all widgets", systemImage: "trash")
        }
    }

    private func editorPillLabel(_ systemName: String, _ title: String) -> some View {
        HStack(spacing: 5) {
            Image(systemName: systemName)
                .font(.caption.weight(.bold))
            Text(title)
                .font(.caption.weight(.semibold))
        }
        .foregroundStyle(.white)
        .padding(.horizontal, 10)
        .frame(height: 34)
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(Color.white.opacity(0.12))
        )
        .contentShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
    }

    private func editorPill(_ systemName: String, _ title: String, disabled: Bool = false, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            editorPillLabel(systemName, title)
        }
        .buttonStyle(.plain)
        .disabled(disabled)
        .opacity(disabled ? 0.4 : 1)
    }

    private var editorInspector: some View {
        VStack(spacing: 10) {
            surfaceModePicker
            Group {
                if let id = selectedWidgetID, editor.widget(id: id) != nil {
                    WidgetInspector(editor: editor, id: id) {
                        editor.removeWidget(id: id)
                        selectedWidgetID = nil
                    }
                } else {
                    VStack(spacing: 4) {
                        Text("Tap a control to select it")
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(.white)
                        Text("Drag to move, drag the purple corner to resize. Add, save, or load a preset above, then tap Done to play.")
                            .font(.caption)
                            .foregroundStyle(Color.pwMuted)
                            .multilineTextAlignment(.center)
                    }
                    .padding(.vertical, 6)
                }
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity)
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(Color.black.opacity(0.72))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .stroke(Color.white.opacity(0.10), lineWidth: 1)
        )
    }

    /// Picks how the game image (outside widgets) drives the mouse. Inspired
    /// by VoidLink's per-profile touch modes.
    private var surfaceModePicker: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Image(systemName: "hand.tap")
                    .font(.caption.weight(.bold))
                    .foregroundStyle(Color.pwAccent)
                Text("TOUCH SURFACE")
                    .font(.caption.weight(.bold))
                    .foregroundStyle(Color.pwMuted)
                Spacer(minLength: 0)
            }
            HStack(spacing: 6) {
                ForEach(TouchSurfaceMode.allCases) { mode in
                    let selected = editor.profile.surfaceMode == mode
                    Button {
                        editor.setSurfaceMode(mode)
                    } label: {
                        Text(mode.title)
                            .font(.caption2.weight(.semibold))
                            .lineLimit(1)
                            .minimumScaleFactor(0.75)
                            .foregroundStyle(selected ? Color.black : Color.white)
                            .frame(maxWidth: .infinity)
                            .frame(height: 30)
                            .background(
                                RoundedRectangle(cornerRadius: 8, style: .continuous)
                                    .fill(selected ? Color.pwAccent : Color.white.opacity(0.10))
                            )
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("Touch surface mode: \(mode.title)")
                }
            }
            Text(editor.profile.surfaceMode.detail)
                .font(.caption2)
                .foregroundStyle(Color.pwMuted)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func beginEditing() {
        stream.releaseAllInputs()
        showKeyboard = false
        keyboardFocused = false
        selectedWidgetID = nil
        editingProfile = true
    }

    private func finishEditing() {
        stream.releaseAllInputs()
        selectedWidgetID = nil
        editingProfile = false
        saveProfile()
    }

    private func applyPreset(_ preset: TouchProfile) {
        editor.applyPreset(preset)
        selectedWidgetID = nil
    }

    private func beginSavingPreset() {
        let current = editor.profile.name.trimmingCharacters(in: .whitespacesAndNewlines)
        if !current.isEmpty,
           savedPresets.contains(where: { $0.name.caseInsensitiveCompare(current) == .orderedSame }) {
            presetNameDraft = current
        } else {
            presetNameDraft = current.isEmpty ? "My Preset" : "\(current) Custom"
        }
        showSavePresetPrompt = true
    }

    private func saveCurrentAsPreset(named name: String) {
        do {
            let saved = try presetStore.save(editor.profile, named: name)
            savedPresets = presetStore.loadAll()
            profileAlert = "Saved preset \"\(saved.name)\". Load it any time from Presets."
        } catch {
            profileAlert = "Could not save the preset: \(error.localizedDescription)"
        }
    }

    private func deleteSavedPreset(_ preset: TouchProfile) {
        do {
            try presetStore.delete(preset)
            savedPresets = presetStore.loadAll()
        } catch {
            profileAlert = "Could not delete the preset: \(error.localizedDescription)"
        }
    }

    private func saveProfile() {
        do {
            try profileStore.save(editor.profile, for: game.id)
        } catch {
            profileAlert = "Could not save the touch profile: \(error.localizedDescription)"
        }
    }

    private func handleImport(_ result: Result<[URL], Error>) {
        switch result {
        case .success(let urls):
            guard let url = urls.first else { return }
            let accessing = url.startAccessingSecurityScopedResource()
            defer {
                if accessing {
                    url.stopAccessingSecurityScopedResource()
                }
            }
            do {
                let data = try Data(contentsOf: url)
                let imported = try TouchProfile.decode(data)
                editor.replace(with: imported)
                selectedWidgetID = nil
            } catch {
                profileAlert = "Could not import that profile: \(error.localizedDescription)"
            }
        case .failure(let error):
            if (error as NSError).code != NSUserCancelledError {
                profileAlert = "Could not import that profile: \(error.localizedDescription)"
            }
        }
    }

    // MARK: - Input helpers

    private func key(_ vk: UInt16, _ down: Bool) {
        stream.sendKey(vk: vk, down: down)
    }

    private func tapKey(_ vk: UInt16) {
        stream.sendKey(vk: vk, down: true)
        stream.sendKey(vk: vk, down: false)
    }

    private func mouseButton(_ button: Int, _ down: Bool) {
        // A dedicated mouse button widget presses the button at the PC's
        // current cursor position. Sending it as a zero-delta relative event
        // avoids teleporting the PC pointer back to an old absolute touch
        // position while looking around with the trackpad.
        stream.sendMouse(["relative": true, "dx": 0, "dy": 0, "button": button, "down": down])
    }

    private func handleTypedText(_ value: String) {
        if value.count < lastTypedCount {
            tapKey(VirtualKeys.backspace)
        } else if value.count == lastTypedCount + 1, let added = value.last {
            if let vk = VirtualKeys.vk(for: added) {
                tapKey(vk)
            }
        }
        lastTypedCount = value.count
        if value.count >= 32 {
            keyboardText = ""
            lastTypedCount = 0
        }
    }
}

// MARK: - Touch surface

struct TouchSurfaceView: UIViewRepresentable {
    var relative: Bool
    var videoAspect: CGFloat = 16.0 / 9.0
    var surfaceMode: TouchSurfaceMode = .defaultMode
    var onAbsoluteMove: (CGFloat, CGFloat) -> Void
    var onAbsoluteButton: (CGFloat, CGFloat, Int, Bool) -> Void
    var onRelativeMove: (Int, Int) -> Void
    var onRelativeButton: (Int, Bool) -> Void

    func makeUIView(context: Context) -> TouchSurfaceUIView {
        let view = TouchSurfaceUIView()
        view.isMultipleTouchEnabled = true
        view.backgroundColor = .clear
        return view
    }

    func updateUIView(_ uiView: TouchSurfaceUIView, context: Context) {
        uiView.relative = relative
        uiView.videoAspect = videoAspect
        uiView.surfaceMode = surfaceMode
        uiView.onAbsoluteMove = onAbsoluteMove
        uiView.onAbsoluteButton = onAbsoluteButton
        uiView.onRelativeMove = onRelativeMove
        uiView.onRelativeButton = onRelativeButton
    }
}

final class TouchSurfaceUIView: UIView {
    var relative = false
    var videoAspect: CGFloat = 16.0 / 9.0
    var surfaceMode: TouchSurfaceMode = .defaultMode {
        didSet {
            guard oldValue != surfaceMode else { return }
            cancelActiveGesture()
        }
    }
    var onAbsoluteMove: ((CGFloat, CGFloat) -> Void)?
    var onAbsoluteButton: ((CGFloat, CGFloat, Int, Bool) -> Void)?
    var onRelativeMove: ((Int, Int) -> Void)?
    var onRelativeButton: ((Int, Bool) -> Void)?

    /// One-finger movement beyond this turns a press into a drag / look gesture.
    static let dragThreshold: CGFloat = 10
    /// Stationary press duration before holding the left button at the finger.
    /// Long enough that a normal tap or the start of a drag (which often
    /// begins 50-150 ms after touch-down) never warps the pointer to the
    /// finger first; only an intentional press-and-hold does.
    static let longPressDelay: TimeInterval = 0.35
    /// Taps closer together than this (and near each other) start a tap-drag
    /// in touchpad mode, like a laptop trackpad. Matches VoidLink's
    /// QUICK_TAP_TIME_INTERVAL (0.2 s) and adjacency radius (300 pt).
    static let doubleTapInterval: TimeInterval = 0.2
    static let doubleTapDistance: CGFloat = 300

    private enum SurfaceState {
        case idle
        case pendingLeft(UITouch)
        case left(UITouch)
        case right
        case direct(UITouch)
        case trackpadSingle(UITouch)
        case trackpadLeft(UITouch)
        case trackpadMulti
        case trackpadRight
        /// A finger is still down after a gesture finished (right drag, tap
        /// chord, etc.); ignore all touches until the surface is clear.
        case suppress
    }

    private weak var primaryTouch: UITouch?
    private var activeTouches: [UITouch] = []
    private var surfaceState: SurfaceState = .idle
    private var pressGeneration = 0
    private var leftUsesAbsolute = false
    private var lastPoint = CGPoint.zero
    private var touchStartPoint = CGPoint.zero
    private var touchStartNormalized = CGPoint(x: 0.5, y: 0.5)
    private var lastNormalized = CGPoint(x: 0.5, y: 0.5)
    private var accumX: CGFloat = 0
    private var accumY: CGFloat = 0
    private var totalMove: CGFloat = 0
    private var trackpadMoved = false
    private var lastTapTime: TimeInterval = 0
    private var lastTapPoint = CGPoint.zero
    private var delayedTapButton: Int?
    private var delayedTapRelease: DispatchWorkItem?
    private var delayedTapPoint = CGPoint.zero

    /// Whether movement from a touch-down point has become a drag.
    static func isDrag(from start: CGPoint, to point: CGPoint, threshold: CGFloat = dragThreshold) -> Bool {
        hypot(point.x - start.x, point.y - start.y) >= threshold
    }

    private func hasActive(_ touch: UITouch) -> Bool {
        activeTouches.contains { $0 === touch }
    }

    private func removeActive(_ touch: UITouch) {
        activeTouches.removeAll { $0 === touch }
    }

    private func centroid(of touches: [UITouch]) -> CGPoint {
        guard !touches.isEmpty else { return lastPoint }
        var sum = CGPoint.zero
        for touch in touches {
            let point = touch.location(in: self)
            sum.x += point.x
            sum.y += point.y
        }
        return CGPoint(x: sum.x / CGFloat(touches.count), y: sum.y / CGFloat(touches.count))
    }

    private func accumulate(_ delta: CGPoint) {
        let sensitivity = TouchStyle.dragSensitivity(for: surfaceMode)
        accumX += delta.x * sensitivity
        accumY += delta.y * sensitivity
    }

    private func emitRelativeMove() {
        let dx = Int(accumX.rounded(.towardZero))
        let dy = Int(accumY.rounded(.towardZero))
        guard dx != 0 || dy != 0 else { return }
        accumX -= CGFloat(dx)
        accumY -= CGFloat(dy)
        onRelativeMove?(dx, dy)
    }

    /// Tap in Touchpad mode: move the cursor to the finger's game point and
    /// click there, so items can be tapped directly anywhere on the picture.
    /// The pointer only moves on a clean tap; drags never warp. The button is
    /// held briefly so a game frame never misses it.
    private func sendAbsoluteClick(_ point: CGPoint, button: Int) {
        releasePendingTap()
        onAbsoluteButton?(point.x, point.y, button, true)
        delayedTapButton = button
        delayedTapPoint = point
        let work = DispatchWorkItem { [weak self] in
            guard let self, self.delayedTapButton == button else { return }
            self.delayedTapButton = nil
            self.delayedTapRelease = nil
            self.onAbsoluteButton?(point.x, point.y, button, false)
        }
        delayedTapRelease = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.045, execute: work)
    }

    private func releasePendingTap() {
        guard let button = delayedTapButton else { return }
        let point = delayedTapPoint
        delayedTapRelease?.cancel()
        delayedTapRelease = nil
        delayedTapButton = nil
        onAbsoluteButton?(point.x, point.y, button, false)
    }

    private func resetSurface() {
        pressGeneration += 1
        surfaceState = .idle
        primaryTouch = nil
        activeTouches.removeAll()
        accumX = 0
        accumY = 0
        totalMove = 0
        trackpadMoved = false
        leftUsesAbsolute = false
    }

    /// Switching touch mode releases whatever the previous mode was holding
    /// and forgets its in-flight gesture so modes cannot mix.
    private func cancelActiveGesture() {
        switch surfaceState {
        case .left:
            if leftUsesAbsolute {
                onAbsoluteButton?(lastNormalized.x, lastNormalized.y, 0, false)
            } else {
                onRelativeButton?(0, false)
            }
        case .right:
            onRelativeButton?(1, false)
        case .direct:
            onAbsoluteButton?(lastNormalized.x, lastNormalized.y, 0, false)
        case .trackpadLeft:
            onRelativeButton?(0, false)
        case .trackpadRight:
            onRelativeButton?(1, false)
        case .idle, .pendingLeft, .suppress, .trackpadSingle, .trackpadMulti:
            break
        }
        releasePendingTap()
        resetSurface()
    }

    // MARK: - Touch entry points

    override func touchesBegan(_ touches: Set<UITouch>, with event: UIEvent?) {
        let newTouches = touches.filter { !hasActive($0) }
        for touch in newTouches {
            let point = touch.location(in: self)
            if relative {
                guard primaryTouch == nil else { continue }
                primaryTouch = touch
                lastPoint = point
                accumX = 0
                accumY = 0
                totalMove = 0
                continue
            }

            // Touchpad mode is relative: the pointer moves from where it
            // already is, so a touch anywhere (including the letterbox bars)
            // is valid. Touchscreen modes map to game pixels, so touches in
            // the black letterbox bars have no game pixel underneath and are
            // ignored.
            guard TouchStyle.acceptsSurfaceTouch(
                at: point,
                in: bounds.size,
                aspect: videoAspect,
                mode: surfaceMode
            ) else { continue }

            if surfaceMode == .trackpad {
                handleTrackpadBegan(touch, at: point)
            } else {
                handleTouchscreenBegan(touch, at: point, normalizedPoint: clampedNormalized(point))
            }
        }
    }

    override func touchesMoved(_ touches: Set<UITouch>, with event: UIEvent?) {
        if relative {
            guard let touch = primaryTouch, touches.contains(touch) else { return }
            let point = touch.location(in: self)
            let delta = CGPoint(x: point.x - lastPoint.x, y: point.y - lastPoint.y)
            lastPoint = point
            totalMove += abs(delta.x) + abs(delta.y)
            accumX += delta.x * 1.6
            accumY += delta.y * 1.6
            emitRelativeMove()
            return
        }
        if surfaceMode == .trackpad {
            guard touches.contains(where: { hasActive($0) }) else { return }
            handleTrackpadMoved()
        } else {
            guard let touch = primaryTouch, touches.contains(touch) else { return }
            handleTouchscreenMoved(touch)
        }
    }

    override func touchesEnded(_ touches: Set<UITouch>, with event: UIEvent?) {
        handleEnded(touches, cancelled: false)
    }

    override func touchesCancelled(_ touches: Set<UITouch>, with event: UIEvent?) {
        handleEnded(touches, cancelled: true)
    }

    private func handleEnded(_ touches: Set<UITouch>, cancelled: Bool) {
        if relative {
            guard let touch = primaryTouch, touches.contains(touch) else { return }
            if !cancelled && totalMove < 12 {
                onRelativeButton?(0, true)
                onRelativeButton?(0, false)
            }
            primaryTouch = nil
            return
        }
        if surfaceMode == .trackpad {
            handleTrackpadEnded(touches, cancelled: cancelled)
        } else {
            handleTouchscreenEnded(touches, cancelled: cancelled)
        }
    }

    // MARK: - Touchscreen modes (.hybrid and .direct)

    private func handleTouchscreenBegan(_ touch: UITouch, at point: CGPoint, normalizedPoint: CGPoint) {
        switch surfaceState {
        case .idle:
            activeTouches.append(touch)
            guard activeTouches.count == 1, let first = activeTouches.first else { return }
            primaryTouch = first
            lastPoint = point
            touchStartPoint = point
            accumX = 0
            accumY = 0
            trackpadMoved = false
            let clamped = clampedNormalized(point)
            touchStartNormalized = clamped
            lastNormalized = clamped
            if surfaceMode == .direct {
                surfaceState = .direct(first)
                onAbsoluteMove?(clamped.x, clamped.y)
                onAbsoluteButton?(clamped.x, clamped.y, 0, true)
            } else {
                // Do not warp the PC pointer to the finger yet: a tap clicks at
                // the finger on lift, a stationary press holds left there, and
                // a drag moves relatively from the pointer's previous position.
                surfaceState = .pendingLeft(first)
                beginPressTimer(first)
            }
        case .pendingLeft, .left:
            activeTouches.append(touch)
            if activeTouches.count >= 2 {
                beginRightButtonGesture()
            }
        case .right, .suppress, .direct:
            activeTouches.append(touch)
        case .trackpadSingle, .trackpadLeft, .trackpadMulti, .trackpadRight:
            // Unreachable while in a touchscreen mode; reset cleanly.
            activeTouches.append(touch)
        }
    }

    private func handleTouchscreenMoved(_ touch: UITouch) {
        let point = touch.location(in: self)
        let delta = CGPoint(x: point.x - lastPoint.x, y: point.y - lastPoint.y)
        lastPoint = point
        let normalizedPoint = clampedNormalized(point)
        lastNormalized = normalizedPoint
        switch surfaceState {
        case .pendingLeft(let pending) where pending === touch:
            if Self.isDrag(from: touchStartPoint, to: point, threshold: TouchStyle.dragThreshold(for: surfaceMode)) {
                pressGeneration += 1
                accumX = 0
                accumY = 0
                leftUsesAbsolute = false
                surfaceState = .left(touch)
                onRelativeButton?(0, true)
                accumulate(delta)
                emitRelativeMove()
            }
        case .left(let held) where held === touch:
            // A press-and-hold that starts moving continues as a relative drag
            // (the pointer does not snap back to the finger).
            if leftUsesAbsolute {
                leftUsesAbsolute = false
                accumX = 0
                accumY = 0
            }
            accumulate(delta)
            emitRelativeMove()
        case .right:
            accumulate(delta)
            emitRelativeMove()
        case .direct(let held) where held === touch:
            onAbsoluteMove?(normalizedPoint.x, normalizedPoint.y)
        default:
            break
        }
    }

    private func beginPressTimer(_ touch: UITouch) {
        pressGeneration += 1
        let generation = pressGeneration
        DispatchQueue.main.asyncAfter(deadline: .now() + Self.longPressDelay) { [weak self, weak touch] in
            guard let self, let touch, generation == self.pressGeneration else { return }
            self.beginAbsoluteHold(touch)
        }
    }

    /// A stationary press holds the left button at the finger, so press-and-
    /// hold works like a touchscreen. Any later movement is relative.
    private func beginAbsoluteHold(_ touch: UITouch) {
        guard case .pendingLeft(let pending) = surfaceState, pending === touch else { return }
        pressGeneration += 1
        accumX = 0
        accumY = 0
        leftUsesAbsolute = true
        surfaceState = .left(touch)
        onAbsoluteButton?(touchStartNormalized.x, touchStartNormalized.y, 0, true)
    }

    /// A second finger landed while one was down: hold the right mouse button
    /// and move relatively from the current pointer position until a lift.
    private func beginRightButtonGesture() {
        pressGeneration += 1
        if case .left = surfaceState {
            if leftUsesAbsolute {
                onAbsoluteButton?(lastNormalized.x, lastNormalized.y, 0, false)
            } else {
                onRelativeButton?(0, false)
            }
        }
        accumX = 0
        accumY = 0
        leftUsesAbsolute = false
        surfaceState = .right
        onRelativeButton?(1, true)
    }

    private func handleTouchscreenEnded(_ touches: Set<UITouch>, cancelled: Bool) {
        let ending = touches.filter { hasActive($0) }
        guard !ending.isEmpty else { return }
        switch surfaceState {
        case .right:
            // Either finger lifting ends the right-button hold; any other
            // finger stays inert until it also lifts.
            for touch in ending { removeActive(touch) }
            pressGeneration += 1
            onRelativeButton?(1, false)
            if activeTouches.isEmpty {
                resetSurface()
            } else {
                surfaceState = .suppress
            }
        case .pendingLeft(let pending):
            if ending.contains(where: { $0 === pending }) {
                pressGeneration += 1
                if !cancelled {
                    // Quick tap: left click at the original touch-down point.
                    // Hold the button briefly so a game frame never misses it.
                    let x = touchStartNormalized.x
                    let y = touchStartNormalized.y
                    onAbsoluteButton?(x, y, 0, true)
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.045) { [weak self] in
                        self?.onAbsoluteButton?(x, y, 0, false)
                    }
                }
                removeActive(pending)
                if activeTouches.isEmpty {
                    resetSurface()
                } else {
                    surfaceState = .suppress
                }
            } else {
                for touch in ending { removeActive(touch) }
                if activeTouches.isEmpty { resetSurface() }
            }
        case .left(let held):
            if ending.contains(where: { $0 === held }) {
                pressGeneration += 1
                if leftUsesAbsolute {
                    onAbsoluteButton?(lastNormalized.x, lastNormalized.y, 0, false)
                } else {
                    onRelativeButton?(0, false)
                }
                removeActive(held)
                if activeTouches.isEmpty {
                    resetSurface()
                } else {
                    surfaceState = .suppress
                }
            } else {
                for touch in ending { removeActive(touch) }
                if activeTouches.isEmpty { resetSurface() }
            }
        case .direct(let held):
            if ending.contains(where: { $0 === held }) {
                onAbsoluteButton?(lastNormalized.x, lastNormalized.y, 0, false)
                removeActive(held)
                if activeTouches.isEmpty {
                    resetSurface()
                } else {
                    surfaceState = .suppress
                }
            } else {
                for touch in ending { removeActive(touch) }
                if activeTouches.isEmpty { resetSurface() }
            }
        case .suppress, .idle:
            for touch in ending { removeActive(touch) }
            if activeTouches.isEmpty { resetSurface() }
        case .trackpadSingle, .trackpadLeft, .trackpadMulti, .trackpadRight:
            // Unreachable in touchscreen modes, but reset defensively.
            for touch in ending { removeActive(touch) }
            if activeTouches.isEmpty { resetSurface() }
        }
    }

    // MARK: - Trackpad mode

    private func handleTrackpadBegan(_ touch: UITouch, at point: CGPoint) {
        switch surfaceState {
        case .idle:
            releasePendingTap()
            activeTouches.append(touch)
            guard activeTouches.count == 1, let first = activeTouches.first else { return }
            primaryTouch = first
            lastPoint = point
            touchStartPoint = point
            touchStartNormalized = clampedNormalized(point)
            accumX = 0
            accumY = 0
            trackpadMoved = false
            let now = touch.timestamp
            let isDoubleTap = now - lastTapTime >= 0
                && now - lastTapTime <= Self.doubleTapInterval
                && hypot(point.x - lastTapPoint.x, point.y - lastTapPoint.y) <= Self.doubleTapDistance
            if isDoubleTap {
                // Second quick tap: put the pointer on this finger (the first
                // tap already clicked there) and hold left from touch-down so
                // dragging is a laptop-style tap-drag starting at the finger.
                // A plain lift is a second click.
                lastTapTime = 0
                let clamped = clampedNormalized(point)
                touchStartNormalized = clamped
                lastNormalized = clamped
                onAbsoluteMove?(clamped.x, clamped.y)
                surfaceState = .trackpadLeft(first)
                onRelativeButton?(0, true)
            } else {
                surfaceState = .trackpadSingle(first)
            }
        case .trackpadSingle, .trackpadLeft:
            activeTouches.append(touch)
            if activeTouches.count >= 2 {
                if case .trackpadLeft = surfaceState {
                    // A second finger cancels a tap-drag.
                    releasePendingTap()
                    onRelativeButton?(0, false)
                }
                beginTrackpadMulti()
            }
        case .trackpadMulti, .trackpadRight, .suppress:
            activeTouches.append(touch)
            if case .trackpadMulti = surfaceState, activeTouches.count > 2 {
                // Three or more fingers never click or drag; wait until clear.
                trackpadMoved = true
            }
        case .pendingLeft, .left, .right, .direct:
            activeTouches.append(touch)
        }
    }

    private func beginTrackpadMulti() {
        pressGeneration += 1
        let center = centroid(of: activeTouches)
        lastPoint = center
        touchStartPoint = center
        accumX = 0
        accumY = 0
        trackpadMoved = false
        surfaceState = .trackpadMulti
    }

    private func handleTrackpadMoved() {
        guard let primary = primaryTouch else { return }
        switch surfaceState {
        case .trackpadSingle(let touch):
            guard touch === primary else { return }
            let point = primary.location(in: self)
            if !trackpadMoved {
                // Ignore pre-threshold wobble and drop the initial delta so
                // the pointer starts moving smoothly from where it was.
                if Self.isDrag(from: touchStartPoint, to: point, threshold: TouchStyle.dragThreshold(for: .trackpad)) {
                    trackpadMoved = true
                    lastPoint = point
                }
                return
            }
            let delta = CGPoint(x: point.x - lastPoint.x, y: point.y - lastPoint.y)
            lastPoint = point
            accumulate(delta)
            emitRelativeMove()
        case .trackpadLeft(let touch):
            guard touch === primary else { return }
            let point = primary.location(in: self)
            let delta = CGPoint(x: point.x - lastPoint.x, y: point.y - lastPoint.y)
            lastPoint = point
            trackpadMoved = true
            accumulate(delta)
            emitRelativeMove()
        case .trackpadMulti:
            guard activeTouches.count == 2 else { return }
            let center = centroid(of: activeTouches)
            if Self.isDrag(from: touchStartPoint, to: center, threshold: TouchStyle.dragThreshold(for: .trackpad)) {
                // Two-finger drag in a game is a right-button drag (spin the
                // character / rotate the camera); movement before the
                // threshold is dropped so look does not jump.
                trackpadMoved = true
                lastPoint = center
                surfaceState = .trackpadRight
                onRelativeButton?(1, true)
            }
        case .trackpadRight:
            let center = centroid(of: activeTouches)
            let delta = CGPoint(x: center.x - lastPoint.x, y: center.y - lastPoint.y)
            lastPoint = center
            accumulate(delta)
            emitRelativeMove()
        case .suppress, .idle, .pendingLeft, .left, .right, .direct:
            break
        }
    }

    private func handleTrackpadEnded(_ touches: Set<UITouch>, cancelled: Bool) {
        let ending = touches.filter { hasActive($0) }
        guard !ending.isEmpty else { return }
        switch surfaceState {
        case .trackpadSingle(let touch):
            if ending.contains(where: { $0 === touch }) {
                if !cancelled && !trackpadMoved {
                    // Clean tap: warp to the finger and left click there, so
                    // items can be tapped directly from anywhere on screen.
                    sendAbsoluteClick(touchStartNormalized, button: 0)
                    lastTapTime = touch.timestamp
                    lastTapPoint = touchStartPoint
                }
                for item in ending { removeActive(item) }
                if activeTouches.isEmpty {
                    resetSurface()
                } else {
                    surfaceState = .suppress
                }
            } else {
                for item in ending { removeActive(item) }
                if activeTouches.isEmpty { resetSurface() }
            }
        case .trackpadLeft(let touch):
            if ending.contains(where: { $0 === touch }) {
                onRelativeButton?(0, false)
                for item in ending { removeActive(item) }
                if activeTouches.isEmpty {
                    resetSurface()
                } else {
                    surfaceState = .suppress
                }
            } else {
                for item in ending { removeActive(item) }
                if activeTouches.isEmpty { resetSurface() }
            }
        case .trackpadMulti:
            // A two-finger tap that never dragged is a right click; a
            // cancelled gesture never clicks.
            if !cancelled && !trackpadMoved && activeTouches.count == 2 {
                // Two-finger tap: warp to the fingers' midpoint and right click.
                sendAbsoluteClick(clampedNormalized(centroid(of: activeTouches)), button: 1)
            }
            for item in ending { removeActive(item) }
            if activeTouches.isEmpty {
                resetSurface()
            } else {
                surfaceState = .suppress
            }
        case .trackpadRight:
            onRelativeButton?(1, false)
            for item in ending { removeActive(item) }
            if activeTouches.isEmpty {
                resetSurface()
            } else {
                surfaceState = .suppress
            }
        case .suppress, .idle:
            for item in ending { removeActive(item) }
            if activeTouches.isEmpty { resetSurface() }
        case .pendingLeft, .left, .right, .direct:
            for item in ending { removeActive(item) }
            if activeTouches.isEmpty { resetSurface() }
        }
    }

    private func normalized(_ point: CGPoint) -> CGPoint? {
        VideoFit.normalized(point, in: bounds.size, aspect: videoAspect)
    }

    private func clampedNormalized(_ point: CGPoint) -> CGPoint {
        VideoFit.clampedNormalized(point, in: bounds.size, aspect: videoAspect)
    }
}

// MARK: - Video fit geometry

/// Shared geometry for the aspect-fit game image and the touch surface.
/// Keeping both on the same fitted rectangle removes the horizontal/vertical
/// offset that occurred when touches were normalized against the whole screen.
enum VideoFit {
    static func rect(in container: CGSize, aspect: CGFloat) -> CGRect {
        guard container.width > 0, container.height > 0,
              aspect.isFinite, aspect > 0 else {
            return CGRect(origin: .zero, size: container)
        }
        let containerAspect = container.width / container.height
        let size: CGSize
        if containerAspect > aspect {
            size = CGSize(width: container.height * aspect, height: container.height)
        } else {
            size = CGSize(width: container.width, height: container.width / aspect)
        }
        return CGRect(
            x: (container.width - size.width) / 2,
            y: (container.height - size.height) / 2,
            width: size.width,
            height: size.height
        )
    }

    /// Normalize a point only when it lands on the fitted game image.
    static func normalized(_ point: CGPoint, in container: CGSize, aspect: CGFloat) -> CGPoint? {
        let rect = rect(in: container, aspect: aspect)
        guard rect.width > 0, rect.height > 0 else { return nil }
        guard point.x >= rect.minX, point.x <= rect.maxX,
              point.y >= rect.minY, point.y <= rect.maxY else {
            return nil
        }
        return CGPoint(
            x: min(1, max(0, (point.x - rect.minX) / rect.width)),
            y: min(1, max(0, (point.y - rect.minY) / rect.height))
        )
    }

    /// Normalize for drags: once a touch starts on the game, moving past its
    /// edge clamps to the nearest game edge instead of stopping or wrapping.
    static func clampedNormalized(_ point: CGPoint, in container: CGSize, aspect: CGFloat) -> CGPoint {
        let rect = rect(in: container, aspect: aspect)
        guard rect.width > 0, rect.height > 0 else { return CGPoint(x: 0.5, y: 0.5) }
        return CGPoint(
            x: min(1, max(0, (point.x - rect.minX) / rect.width)),
            y: min(1, max(0, (point.y - rect.minY) / rect.height))
        )
    }

    /// Where the small "show controls" button sits while the UI is hidden.
    /// Prefer the black letterbox bars so it never covers the game at all.
    static func restoreButtonCenter(in container: CGSize, aspect: CGFloat, buttonSize: CGSize) -> CGPoint {
        let rect = rect(in: container, aspect: aspect)
        let margin: CGFloat = 6
        let rightBar = container.width - rect.maxX
        let leftBar = rect.minX
        let bottomBar = container.height - rect.maxY
        if rightBar >= buttonSize.width + margin * 2 {
            return CGPoint(x: rect.maxX + rightBar / 2, y: container.height / 2)
        }
        if leftBar >= buttonSize.width + margin * 2 {
            return CGPoint(x: leftBar / 2, y: container.height / 2)
        }
        if bottomBar >= buttonSize.height + margin * 2 {
            return CGPoint(x: container.width / 2, y: rect.maxY + bottomBar / 2)
        }
        return CGPoint(
            x: container.width - buttonSize.width / 2 - 10,
            y: buttonSize.height / 2 + 10
        )
    }
}

// MARK: - Hold button

final class HoldUIView: UIView {
    var onChange: ((Bool) -> Void)?
    private var activeTouches = Set<UITouch>()
    private var pressed = false

    override init(frame: CGRect) {
        super.init(frame: frame)
        isMultipleTouchEnabled = true
        backgroundColor = .clear
    }

    required init?(coder: NSCoder) {
        super.init(coder: coder)
        isMultipleTouchEnabled = true
        backgroundColor = .clear
    }

    override func touchesBegan(_ touches: Set<UITouch>, with event: UIEvent?) {
        activeTouches.formUnion(touches)
        update()
    }

    override func touchesEnded(_ touches: Set<UITouch>, with event: UIEvent?) {
        activeTouches.subtract(touches)
        update()
    }

    override func touchesCancelled(_ touches: Set<UITouch>, with event: UIEvent?) {
        activeTouches.subtract(touches)
        update()
    }

    override func didMoveToWindow() {
        super.didMoveToWindow()
        if window == nil {
            activeTouches.removeAll()
            update()
        }
    }

    private func update() {
        let nowPressed = !activeTouches.isEmpty
        guard nowPressed != pressed else { return }
        pressed = nowPressed
        onChange?(nowPressed)
    }
}

struct HoldTouchView: UIViewRepresentable {
    let onChange: (Bool) -> Void

    func makeUIView(context: Context) -> HoldUIView {
        let view = HoldUIView()
        view.onChange = onChange
        return view
    }

    func updateUIView(_ uiView: HoldUIView, context: Context) {
        uiView.onChange = onChange
    }
}

/// A press-and-hold control that tracks the actual touches on its own view.
/// Unlike a SwiftUI DragGesture, lifting one finger while another finger is
/// still held keeps the control active, and the key/button is always released
/// when the last touch ends or the view disappears.
struct HoldButton<Content: View>: View {
    let action: (Bool) -> Void
    let content: Content
    @State private var active = false

    init(action: @escaping (Bool) -> Void, @ViewBuilder content: () -> Content) {
        self.action = action
        self.content = content()
    }

    var body: some View {
        content
            .background(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .fill(active ? Color.pwAccent.opacity(0.85) : Color.black.opacity(0.55))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .stroke(Color.white.opacity(0.18), lineWidth: 1)
            )
            .contentShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
            .overlay(
                HoldTouchView(onChange: { down in
                    setActive(down)
                })
            )
            .onDisappear {
                setActive(false)
            }
    }

    private func setActive(_ down: Bool) {
        guard active != down else { return }
        active = down
        action(down)
    }
}
