import SwiftUI

@main
struct PocketWinApp: App {
    @Environment(\.scenePhase) private var scenePhase
    @StateObject private var libraryStore: GameLibraryStore
    @StateObject private var jitManager = JITManager()
    @StateObject private var sharedServer: SharedFolderServer
    @StateObject private var imageFetcher: ImageFetcher

    init() {
        let store = GameLibraryStore()
        _libraryStore = StateObject(wrappedValue: store)
        _sharedServer = StateObject(
            wrappedValue: SharedFolderServer(
                sharedRoot: store.sharedDirectory,
                gamesRoot: store.gamesDirectory
            )
        )
        _imageFetcher = StateObject(wrappedValue: ImageFetcher(destination: store.baseImageURL))
    }

    var body: some Scene {
        WindowGroup {
            LibraryView()
                .environmentObject(libraryStore)
                .environmentObject(jitManager)
                .environmentObject(sharedServer)
                .environmentObject(imageFetcher)
                .preferredColorScheme(.dark)
                .onAppear {
                    sharedServer.start(preferredPort: 8080)
                    jitManager.refreshStatus()
                    imageFetcher.startFromEnvironmentIfNeeded()
                }
                .onChange(of: scenePhase) { newPhase in
                    if newPhase == .active {
                        jitManager.refreshStatus()
                        libraryStore.rescanDroppedFolders()
                        libraryStore.refreshSystemImageStatus()
                    }
                }
                .onChange(of: imageFetcher.state) { newState in
                    if case .finished = newState {
                        libraryStore.refreshSystemImageStatus()
                    }
                }
        }
    }
}
