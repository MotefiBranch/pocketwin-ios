import SwiftUI
import UniformTypeIdentifiers

struct LibraryView: View {
    @EnvironmentObject private var library: GameLibraryStore
    @EnvironmentObject private var jitManager: JITManager
    @EnvironmentObject private var sharedServer: SharedFolderServer
    @EnvironmentObject private var imageFetcher: ImageFetcher

    @State private var searchText = ""
    @State private var showingImporter = false
    @State private var showingSharedFolder = false
    @State private var showingSetupWizard = false
    @State private var selectedGameForDetail: GameEntry?
    @State private var activeSessionGame: GameEntry?
    @State private var importErrorMessage: String?
    @State private var useGPUBridge: Bool = GPUBridgeSettings.isEnabled

    private var filteredGames: [GameEntry] {
        let q = searchText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else { return library.games }
        return library.games.filter {
            $0.title.localizedCaseInsensitiveContains(q) ||
            $0.exeRelativePath.localizedCaseInsensitiveContains(q)
        }
    }

    private let columns = [
        GridItem(.adaptive(minimum: 155, maximum: 220), spacing: 14)
    ]

    var body: some View {
        NavigationStack {
            ZStack {
                Color(red: 0.07, green: 0.08, blue: 0.11).ignoresSafeArea()

                ScrollView {
                    VStack(spacing: 16) {
                        statusBanner

                        if filteredGames.isEmpty {
                            emptyLibraryCard
                        } else {
                            LazyVGrid(columns: columns, spacing: 14) {
                                ForEach(filteredGames) { game in
                                    gameCard(game)
                                }
                            }
                            .padding(.horizontal)
                        }
                    }
                    .padding(.vertical, 12)
                }
            }
            .navigationTitle("PocketWin")
            .searchable(text: $searchText, prompt: "Search games or .exe")
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button {
                        showingSetupWizard = true
                    } label: {
                        Image(systemName: library.hasBaseImage ? "cpu" : "exclamationmark.triangle.fill")
                            .foregroundStyle(library.hasBaseImage ? Color.cyan : Color.orange)
                    }
                }
                ToolbarItemGroup(placement: .topBarTrailing) {
                    Button {
                        showingSharedFolder = true
                    } label: {
                        Image(systemName: "folder.badge.gearshape")
                    }
                    Button {
                        showingImporter = true
                    } label: {
                        Image(systemName: "plus.circle.fill")
                            .font(.title3)
                    }
                }
            }
            .fileImporter(
                isPresented: $showingImporter,
                allowedContentTypes: [.zip, .folder],
                allowsMultipleSelection: false
            ) { result in
                handleImportResult(result)
            }
            .sheet(isPresented: $showingSharedFolder) {
                SharedFolderSheet(sharedURL: library.sharedDirectory, port: sharedServer.port, isRunning: sharedServer.isRunning)
            }
            .sheet(isPresented: $showingSetupWizard, onDismiss: {
                useGPUBridge = GPUBridgeSettings.isEnabled
            }) {
                SetupWizardView()
            }
            .sheet(item: $selectedGameForDetail) { game in
                GameDetailSheet(game: game) { gameToPlay in
                    selectedGameForDetail = nil
                    launchGame(gameToPlay)
                }
            }
            .fullScreenCover(item: $activeSessionGame) { game in
                EmulatorSessionView(game: game)
            }
            .alert("Import Error", isPresented: Binding(
                get: { importErrorMessage != nil },
                set: { if !$0 { importErrorMessage = nil } }
            )) {
                Button("OK", role: .cancel) {}
            } message: {
                Text(importErrorMessage ?? "")
            }
            .task {
                jitManager.refreshStatus()
                guard jitManager.state == .active,
                      let id = PendingLaunch.take(),
                      let game = library.games.first(where: { $0.id == id }) else { return }
                launchGame(game)
            }
        }
    }

    private var statusDetail: String {
        if useGPUBridge {
            return "PC GPU Offload • \(GPUBridgeSettings.host):\(GPUBridgeSettings.port) (no base image or JIT needed)"
        }
        switch imageFetcher.state {
        case .downloading:
            return "Downloading base image…"
        case .finished:
            return "Base image staged • \(EntitlementProbe.summary())"
        case .failed(let reason):
            return "Image download failed: \(reason)"
        case .idle:
            return library.hasBaseImage
                ? "Base OS ready • Z:\\ on :\(sharedServer.port) • \(EntitlementProbe.summary())"
                : "Missing pocketwin-base.qcow2 in System folder"
        }
    }

    private func byteString(_ bytes: Int64) -> String {
        let formatter = ByteCountFormatter()
        formatter.countStyle = .file
        return formatter.string(fromByteCount: bytes)
    }

    private var statusBanner: some View {
        VStack(spacing: 12) {
            Picker("Emulation Mode", selection: $useGPUBridge) {
                Text("On-Phone QEMU").tag(false)
                Text("Wi-Fi GPU Bridge").tag(true)
            }
            .pickerStyle(.segmented)
            .onChange(of: useGPUBridge) { newValue in
                GPUBridgeSettings.isEnabled = newValue
            }

            HStack(spacing: 12) {
                Circle()
                    .fill(useGPUBridge ? Color.cyan : jitColor)
                    .frame(width: 10, height: 10)

                VStack(alignment: .leading, spacing: 2) {
                    Text(useGPUBridge ? "Wi-Fi GPU Bridge Mode" : jitTitle)
                        .font(.subheadline.weight(.semibold))
                    Text(statusDetail)
                        .font(.caption2.monospaced())
                        .foregroundStyle(.secondary)
                        .lineLimit(2)

                    if !useGPUBridge, case let .downloading(received, expected) = imageFetcher.state {
                        ProgressView(value: expected > 0 ? Double(received) / Double(expected) : nil)
                            .tint(.indigo)
                        Text(expected > 0
                             ? "\(byteString(received)) of \(byteString(expected))"
                             : byteString(received))
                            .font(.caption2.monospaced())
                            .foregroundStyle(.secondary)
                    }
                }

                Spacer()

                if useGPUBridge {
                    Button("Connect PC") {
                        launchPCBridgeSession()
                    }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.small)
                    .tint(.cyan)
                } else if jitManager.state != .active {
                    Button("Enable JIT") {
                        jitManager.requestStikDebugJIT()
                    }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.small)
                    .tint(.indigo)
                }
            }
        }
        .padding(14)
        .background(Color.white.opacity(0.06), in: RoundedRectangle(cornerRadius: 14))
        .padding(.horizontal)
    }

    private var emptyLibraryCard: some View {
        VStack(spacing: 14) {
            Image(systemName: "gamecontroller.fill")
                .font(.system(size: 44))
                .foregroundStyle(.indigo)
            Text("No Games Imported")
                .font(.headline)
            Text("Tap + to import a Windows or Unity game (.zip or folder), or drop folders into Files > On My iPhone > PocketWin > Games.")
                .font(.subheadline)
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
            Button {
                showingImporter = true
            } label: {
                Label("Import Game", systemImage: "square.and.arrow.down")
            }
            .buttonStyle(.borderedProminent)
            .tint(.indigo)
        }
        .padding(28)
        .frame(maxWidth: .infinity)
        .background(Color.white.opacity(0.04), in: RoundedRectangle(cornerRadius: 18))
        .padding(.horizontal)
    }

    private func gameCard(_ game: GameEntry) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            ZStack(alignment: .topTrailing) {
                RoundedRectangle(cornerRadius: 12)
                    .fill(
                        LinearGradient(
                            colors: [.indigo.opacity(0.55), .purple.opacity(0.35)],
                            startPoint: .topLeading,
                            endPoint: .bottomTrailing
                        )
                    )
                    .frame(height: 112)
                    .overlay {
                        Image(systemName: game.engineType == .unity ? "cube.transparent.fill" : "terminal.fill")
                            .font(.system(size: 34))
                            .foregroundStyle(.white.opacity(0.9))
                    }

                Text(game.engineType.rawValue)
                    .font(.caption2.bold())
                    .padding(.horizontal, 8)
                    .padding(.vertical, 4)
                    .background(.ultraThinMaterial, in: Capsule())
                    .padding(8)
            }

            VStack(alignment: .leading, spacing: 3) {
                Text(game.title)
                    .font(.subheadline.weight(.semibold))
                    .lineLimit(1)
                Text(game.exeRelativePath)
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }

            HStack {
                Button {
                    launchGame(game)
                } label: {
                    Label("Play", systemImage: "play.fill")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.small)
                .tint(.indigo)

                Button {
                    selectedGameForDetail = game
                } label: {
                    Image(systemName: "slider.horizontal.3")
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
            }
        }
        .padding(10)
        .background(Color.white.opacity(0.06), in: RoundedRectangle(cornerRadius: 16))
        .contextMenu {
            Button("Settings") { selectedGameForDetail = game }
            Button("Delete", role: .destructive) { library.deleteGame(game) }
        }
    }

    private var jitColor: Color {
        switch jitManager.state {
        case .active: return .green
        case .inactive: return .orange
        case .stikDebugMissing: return .red
        }
    }

    private var jitTitle: String {
        switch jitManager.state {
        case .active: return "JIT Active (CS_DEBUGGED)"
        case .inactive: return "JIT Disabled — Tap to Enable via StikDebug"
        case .stikDebugMissing: return "StikDebug Not Detected"
        }
    }

    private func handleImportResult(_ result: Result<[URL], Error>) {
        switch result {
        case .success(let urls):
            guard let first = urls.first else { return }
            do {
                _ = try library.importItem(from: first)
            } catch {
                importErrorMessage = error.localizedDescription
            }
        case .failure(let error):
            importErrorMessage = error.localizedDescription
        }
    }

    private func launchPCBridgeSession() {
        GPUBridgeSettings.isEnabled = true
        let remoteEntry = GameEntry(
            title: "PC GPU Bridge",
            folderName: "Remote",
            exeRelativePath: "Host Default",
            engineType: .unity
        )
        activeSessionGame = remoteEntry
    }

    private func launchGame(_ game: GameEntry) {
        if useGPUBridge {
            GPUBridgeSettings.isEnabled = true
            activeSessionGame = game
            return
        }
        guard jitManager.state == .active else {
            // StikDebug relaunches the app after enabling JIT, so remember what to resume.
            PendingLaunch.set(game.id)
            jitManager.requestStikDebugJIT { success in
                if !success { PendingLaunch.set(nil) }
            }
            return
        }
        do {
            try sharedServer.writeLaunchManifest(for: game)
            library.markPlayed(game.id)
            activeSessionGame = game
        } catch {
            importErrorMessage = "Could not prepare launch manifest: \(error.localizedDescription)"
        }
    }
}
