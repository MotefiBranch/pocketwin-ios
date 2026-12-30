import SwiftUI

struct LibraryView: View {
    @EnvironmentObject private var app: AppModel
    @SwiftUI.State private var query = ""
    @SwiftUI.State private var showSettings = false

    private let columns = [
        GridItem(.adaptive(minimum: 148, maximum: 210), spacing: 16, alignment: .top)
    ]

    private var filteredGames: [CatalogGame] {
        let terms = query
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased()
            .split(whereSeparator: { $0.isWhitespace })
            .map(String.init)
        guard !terms.isEmpty else { return app.games }
        return app.games.filter { game in
            let haystack = (game.subtitle + " " + game.folderName + " " + game.engine).lowercased()
            return terms.allSatisfy { haystack.contains($0) }
        }
    }

    var body: some View {
        NavigationStack {
            ZStack {
                Color.pwBackground.ignoresSafeArea()
                if app.games.isEmpty {
                    emptyLibraryView
                } else if filteredGames.isEmpty {
                    noSearchResultsView
                } else {
                    ScrollView {
                        LazyVGrid(columns: columns, alignment: .leading, spacing: 22) {
                            ForEach(filteredGames) { game in
                                NavigationLink(value: game) {
                                    GameCard(game: game, metadata: app.metadata(for: game.id))
                                }
                                .buttonStyle(.plain)
                            }
                        }
                        .padding(.horizontal, 16)
                        .padding(.top, 6)
                        .padding(.bottom, 36)
                    }
                    .scrollDismissesKeyboard(.interactively)
                }
            }
            .navigationTitle("Library")
            .navigationDestination(for: CatalogGame.self) { game in
                GameDetailView(game: game)
            }
            .searchable(text: $query, placement: .navigationBarDrawer(displayMode: .always), prompt: "Search games")
            .refreshable {
                await app.refreshCatalog()
            }
            .task {
                // The bridge rescans its library on every catalog request, so
                // a light poll here surfaces downloads while this screen stays
                // open. Returning to the Library triggers an immediate refresh.
                while !Task.isCancelled {
                    try? await Task.sleep(nanoseconds: 5_000_000_000)
                    if Task.isCancelled { break }
                    await app.syncCatalog()
                }
            }
            .onAppear {
                Task { await app.syncCatalog() }
            }
            .toolbar {
                ToolbarItem(placement: .navigationBarLeading) {
                    ConnectionPill(connection: app.connection)
                }
                ToolbarItem(placement: .navigationBarTrailing) {
                    Button {
                        showSettings = true
                    } label: {
                        Image(systemName: "gearshape")
                            .font(.body.weight(.medium))
                    }
                    .accessibilityLabel("Settings")
                }
            }
            .sheet(isPresented: $showSettings) {
                SettingsView()
                    .environmentObject(app)
            }
        }
    }

    // MARK: - Empty states

    @ViewBuilder
    private var emptyLibraryView: some View {
        if case .connecting = app.connection {
            VStack(spacing: 14) {
                ProgressView().tint(.white.opacity(0.7))
                Text("Looking for games on your PC…")
                    .font(.subheadline)
                    .foregroundStyle(Color.pwMuted)
            }
        } else {
            VStack(spacing: 18) {
                ZStack {
                    Circle()
                        .fill(Color.pwSurface)
                        .frame(width: 78, height: 78)
                    Image(systemName: "square.grid.2x2")
                        .font(.system(size: 28, weight: .medium))
                        .foregroundStyle(Color.pwMuted)
                }
                Text(app.isOnline ? "No games in your PC library yet" : "No PC catalog yet")
                    .font(.headline)
                    .multilineTextAlignment(.center)
                Text(emptyMessage)
                    .font(.subheadline)
                    .foregroundStyle(Color.pwMuted)
                    .multilineTextAlignment(.center)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, 12)
                if app.isOnline {
                    Button {
                        Task { await app.refreshCatalog() }
                    } label: {
                        Label("Scan PC library again", systemImage: "arrow.clockwise")
                    }
                    .buttonStyle(SecondaryButtonStyle())
                    .padding(.top, 4)
                }
            }
            .padding(.horizontal, 36)
            .frame(maxWidth: 420)
        }
    }

    private var emptyMessage: String {
        if app.isOnline {
            return "Add your game folders to bridge.json (libraryRoots) or pass --root to the bridge, then scan again."
        }
        return "Connect to the PC bridge in Settings. Once a catalog has been fetched, the last library stays visible here while the PC is offline."
    }

    private var noSearchResultsView: some View {
        VStack(spacing: 12) {
            Image(systemName: "magnifyingglass")
                .font(.system(size: 30, weight: .medium))
                .foregroundStyle(Color.pwFaint)
            Text("No games match “\(query)”")
                .font(.headline)
                .multilineTextAlignment(.center)
            Text("Try a shorter title or clear the search.")
                .font(.subheadline)
                .foregroundStyle(Color.pwMuted)
        }
        .padding(.horizontal, 32)
    }
}

struct GameCard: View {
    let game: CatalogGame
    let metadata: GameMetadata?

    private var coverPath: String? {
        metadata?.images.first?.thumbPath
    }

    private var detailLine: String {
        guard let metadata else { return game.engine }
        var parts: [String] = []
        if !metadata.developer.isEmpty { parts.append(metadata.developer) }
        if !metadata.version.isEmpty { parts.append("v\(metadata.version)") }
        if parts.isEmpty { parts.append(game.engine) }
        return parts.joined(separator: " · ")
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ZStack(alignment: .bottomLeading) {
                Color.pwSurface
                if let coverPath {
                    AuthenticatedImage(path: coverPath)
                        .aspectRatio(contentMode: .fill)
                } else {
                    CoverPlaceholder(title: game.subtitle)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
                LinearGradient(
                    colors: [.clear, .black.opacity(0.55)],
                    startPoint: .center,
                    endPoint: .bottom
                )
                if !appSourceLabel.isEmpty {
                    Text(appSourceLabel)
                        .font(.caption2.weight(.bold))
                        .foregroundStyle(.white.opacity(0.92))
                        .padding(.horizontal, 7)
                        .padding(.vertical, 3)
                        .background(.black.opacity(0.45), in: Capsule())
                        .padding(9)
                }
            }
            .aspectRatio(3.0 / 4.0, contentMode: .fit)
            .frame(maxWidth: .infinity)
            .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 16, style: .continuous)
                    .stroke(Color.pwStroke, lineWidth: 1)
            )

            VStack(alignment: .leading, spacing: 2) {
                Text(game.subtitle)
                    .font(.system(.subheadline, design: .rounded).weight(.semibold))
                    .foregroundStyle(.white.opacity(0.94))
                    .lineLimit(2)
                    .multilineTextAlignment(.leading)
                Text(detailLine)
                    .font(.caption)
                    .foregroundStyle(Color.pwMuted)
                    .lineLimit(1)
            }
            .padding(.horizontal, 2)
        }
        .accessibilityElement(children: .combine)
        .accessibilityLabel("\(game.subtitle). \(detailLine)")
    }

    private var appSourceLabel: String {
        guard let metadata else { return "" }
        if metadata.hasF95Content && metadata.hasLewdCornerContent { return "F95 + LC" }
        if metadata.hasF95Content { return "F95" }
        if metadata.hasLewdCornerContent { return "LC" }
        return ""
    }
}
