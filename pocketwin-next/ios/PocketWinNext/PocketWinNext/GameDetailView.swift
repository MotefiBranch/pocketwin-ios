import SwiftUI

private struct StreamTarget: Identifiable {
    let id = UUID()
    let game: CatalogGame
    let endpoint: StreamEndpoint
}

struct GameDetailView: View {
    @EnvironmentObject private var app: AppModel
    let game: CatalogGame

    @State private var descriptionExpanded = false
    @State private var showSettings = false
    @State private var showMatch = false
    @State private var showViewer = false
    @State private var previewIndex = 0
    @State private var streamTarget: StreamTarget?

    private var metadata: GameMetadata? { app.metadata(for: game.id) }
    private var detailError: String? { app.metadataErrors[game.id] }
    private var isLaunching: Bool { app.launchingGameID == game.id }
    private var isRefreshing: Bool { app.isRefreshing(game.id) || metadata?.refreshing == true }

    private var displayTitle: String {
        if let title = metadata?.title.trimmingCharacters(in: .whitespacesAndNewlines), !title.isEmpty {
            return title
        }
        return game.subtitle
    }

    private var metaParts: [String] {
        guard let metadata else { return [] }
        var parts: [String] = []
        if !metadata.developer.isEmpty { parts.append(metadata.developer) }
        if !metadata.version.isEmpty { parts.append("Version \(metadata.version)") }
        if !metadata.updated.isEmpty { parts.append("Updated \(PrettyDate.display(metadata.updated))") }
        return parts
    }

    var body: some View {
        ScrollView {
            VStack(spacing: 0) {
                hero
                VStack(alignment: .leading, spacing: 22) {
                    titleBlock
                    offlineBanner
                    playRow
                    content
                }
                .padding(.horizontal, 20)
                .padding(.top, 18)
                .padding(.bottom, 40)
            }
        }
        .background(Color.pwBackground.ignoresSafeArea())
        .navigationTitle("")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItemGroup(placement: .navigationBarTrailing) {
                Menu {
                    Button {
                        Task { _ = await app.loadMetadata(for: game.id, force: true) }
                    } label: {
                        Label("Refresh details", systemImage: "arrow.clockwise")
                    }
                    Button {
                        showMatch = true
                    } label: {
                        Label("Change match…", systemImage: "link")
                    }
                    if let urlString = metadata?.f95?.url, metadata?.f95?.matched == true, let url = URL(string: urlString) {
                        Link(destination: url) {
                            Label("Open F95 thread", systemImage: "safari")
                        }
                    }
                    if let urlString = metadata?.lewdcorner?.url, metadata?.lewdcorner?.matched == true, let url = URL(string: urlString) {
                        Link(destination: url) {
                            Label("Open LewdCorner thread", systemImage: "safari")
                        }
                    }
                } label: {
                    Image(systemName: "ellipsis.circle")
                        .font(.body.weight(.medium))
                }
                .accessibilityLabel("More actions")

                Button {
                    showSettings = true
                } label: {
                    Image(systemName: "gearshape")
                        .font(.body.weight(.medium))
                }
                .accessibilityLabel("Settings")
            }
        }
        .task(id: game.id) {
            _ = await app.loadMetadata(for: game.id)
        }
        .sheet(isPresented: $showSettings) {
            SettingsView().environmentObject(app)
        }
        .sheet(isPresented: $showMatch) {
            MatchView(game: game, metadata: metadata).environmentObject(app)
        }
        .fullScreenCover(isPresented: $showViewer) {
            ImageViewerView(images: metadata?.images ?? [], initialIndex: previewIndex)
        }
        .fullScreenCover(item: $streamTarget) { target in
            StreamView(game: target.game, endpoint: target.endpoint)
        }
        .alert(
            app.playAlert?.title ?? "",
            isPresented: Binding(
                get: { app.playAlert != nil },
                set: { if !$0 { app.playAlert = nil } }
            ),
            presenting: app.playAlert
        ) { _ in
            Button("OK", role: .cancel) { app.playAlert = nil }
        } message: { alert in
            Text(alert.message)
        }
    }

    // MARK: - Hero and title

    private var hero: some View {
        ZStack(alignment: .bottomTrailing) {
            if let cover = metadata?.images.first?.displayPath {
                AuthenticatedImage(path: cover, contentMode: .fill)
                    .frame(maxWidth: .infinity)
            } else {
                CoverPlaceholder(title: game.subtitle)
            }
        }
        .aspectRatio(4.0 / 3.0, contentMode: .fit)
        .frame(maxWidth: .infinity)
        .clipped()
        .overlay(alignment: .bottom) {
            LinearGradient(
                colors: [.clear, Color.pwBackground.opacity(0.65), Color.pwBackground],
                startPoint: .top,
                endPoint: .bottom
            )
            .frame(height: 130)
            .allowsHitTesting(false)
        }
        .overlay(alignment: .topTrailing) {
            if isRefreshing {
                HStack(spacing: 6) {
                    ProgressView().controlSize(.mini).tint(.white)
                    Text("Updating")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(.white.opacity(0.85))
                }
                .padding(.horizontal, 9)
                .padding(.vertical, 6)
                .background(.black.opacity(0.45), in: Capsule())
                .padding(12)
            }
        }
        .overlay(alignment: .bottomLeading) {
            if !game.engine.isEmpty {
                Text(game.engine)
                    .font(.caption2.weight(.bold))
                    .foregroundStyle(.white.opacity(0.88))
                    .padding(.horizontal, 9)
                    .padding(.vertical, 5)
                    .background(.black.opacity(0.42), in: Capsule())
                    .padding(14)
            }
        }
    }

    private var titleBlock: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(displayTitle)
                .font(.system(size: 29, weight: .bold, design: .rounded))
                .foregroundStyle(.white)
                .fixedSize(horizontal: false, vertical: true)
            if !metaParts.isEmpty {
                Text(metaParts.joined(separator: "  ·  "))
                    .font(.subheadline)
                    .foregroundStyle(Color.pwMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let fetchedAt = metadata?.fetchedAt, !fetchedAt.isEmpty {
                Text("Details fetched \(PrettyDate.display(fetchedAt))")
                    .font(.caption2)
                    .foregroundStyle(Color.pwFaint)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    @ViewBuilder
    private var offlineBanner: some View {
        if !app.isOnline, app.hasCredentials {
            HStack(alignment: .top, spacing: 9) {
                Image(systemName: "wifi.slash")
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(.orange)
                Text(metadata == nil
                     ? "You're offline. Reconnect to your PC to load details and play."
                     : "Showing saved details. Reconnect to your PC to refresh or play.")
                    .font(.footnote)
                    .foregroundStyle(.white.opacity(0.78))
                    .fixedSize(horizontal: false, vertical: true)
            }
            .padding(12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .fill(Color.orange.opacity(0.10))
            )
        }
    }

    private var playRow: some View {
        HStack(spacing: 12) {
            Button {
                if app.isOnline, let endpoint = app.streamEndpoint {
                    streamTarget = StreamTarget(game: game, endpoint: endpoint)
                } else {
                    // Offline or missing stream info: keep the honest bridge
                    // launch error path instead of opening a dead stream.
                    app.play(game)
                }
            } label: {
                HStack(spacing: 8) {
                    if isLaunching {
                        ProgressView().tint(.white)
                    } else {
                        Image(systemName: "play.fill")
                    }
                    Text(isLaunching ? "Launching…" : "Play")
                }
            }
            .buttonStyle(PrimaryButtonStyle(enabled: !isLaunching))
            .disabled(isLaunching)

            Button {
                showMatch = true
            } label: {
                Image(systemName: "slider.horizontal.3")
                    .font(.body.weight(.semibold))
                    .frame(width: 22, height: 22)
            }
            .buttonStyle(SecondaryButtonStyle())
            .accessibilityLabel("Change matched forum threads")
        }
    }

    private func beginPlay() {
        guard app.isOnline else {
            app.play(game)
            return
        }
        guard let endpoint = app.streamEndpoint else {
            app.playAlert = PlayAlert(
                title: "Stream unavailable",
                message: "Reconnect to your PC bridge so PocketWin can find the game stream port."
            )
            return
        }
        streamTarget = StreamTarget(game: game, endpoint: endpoint)
    }

    // MARK: - Metadata content

    @ViewBuilder
    private var content: some View {
        if let metadata, metadata.hasUsefulContent {
            usefulContent(metadata)
        } else if let metadata, metadata.isBlocked {
            blockedCard(metadata)
        } else if metadata?.status == "unmatched" {
            unmatchedCard(metadata)
        } else if let detailError {
            errorCard(detailError)
        } else if app.isOnline || app.connection.isBusy {
            loadingCard
        } else {
            offlineNoDetailsCard
        }
    }

    @ViewBuilder
    private func usefulContent(_ metadata: GameMetadata) -> some View {
        warningCard(metadata.warnings.filter { !$0.localizedCaseInsensitiveContains("No preview images") })

        if !metadata.description.isEmpty {
            VStack(alignment: .leading, spacing: 10) {
                SectionHeader(title: "About")
                Text(metadata.description)
                    .font(.system(size: 15.5))
                    .lineSpacing(5)
                    .foregroundStyle(.white.opacity(0.86))
                    .lineLimit(descriptionExpanded ? nil : 9)
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
                if metadata.description.count > 280 {
                    Button(descriptionExpanded ? "Show less" : "Read more") {
                        withAnimation(.easeInOut(duration: 0.2)) {
                            descriptionExpanded.toggle()
                        }
                    }
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(Color.pwTeal)
                }
            }
        }

        let labels = metadata.allLabels
        if !labels.isEmpty {
            VStack(alignment: .leading, spacing: 10) {
                SectionHeader(title: "Genres & tags")
                FlowLayout(spacing: 8) {
                    ForEach(labels, id: \.self) { label in
                        TagChip(text: label)
                    }
                }
            }
        }

        if !metadata.images.isEmpty {
            VStack(alignment: .leading, spacing: 10) {
                SectionHeader(title: "Gallery", trailing: "\(metadata.images.count)")
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 12) {
                        ForEach(metadata.images.indices, id: \.self) { index in
                            Button {
                                previewIndex = index
                                showViewer = true
                            } label: {
                                AuthenticatedImage(path: metadata.images[index].thumbPath)
                                    .frame(width: 264, height: 148)
                                    .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                                    .overlay(
                                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                                            .stroke(Color.pwStroke, lineWidth: 1)
                                    )
                            }
                            .buttonStyle(.plain)
                            .accessibilityLabel("Open gallery image \(index + 1) of \(metadata.images.count)")
                        }
                    }
                    .padding(.vertical, 1)
                }
            }
        }

        VStack(alignment: .leading, spacing: 10) {
            SectionHeader(title: "Sources")
            VStack(spacing: 0) {
                SourceRow(name: "F95zone", info: metadata.f95, emptyMessage: "No F95 match yet")
                Divider().overlay(Color.pwStroke).padding(.leading, 50)
                SourceRow(name: "LewdCorner", info: metadata.lewdcorner, emptyMessage: "No LewdCorner match yet")
            }
            .background(
                RoundedRectangle(cornerRadius: 16, style: .continuous)
                    .fill(Color.pwCard)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 16, style: .continuous)
                    .stroke(Color.pwStroke, lineWidth: 1)
            )
        }
    }

    private var loadingCard: some View {
        StateCard(
            icon: "sparkles",
            iconColor: Color.pwAccent,
            title: "Looking up game details…",
            message: "Checking F95 and LewdCorner for a matching thread. Cached details appear instantly next time.",
            showsProgress: true
        )
    }

    private var offlineNoDetailsCard: some View {
        StateCard(
            icon: "wifi.slash",
            iconColor: .orange,
            title: "Details aren't available offline yet",
            message: "Reconnect to your PC to fetch the description, tags and gallery for this game."
        )
    }

    private func errorCard(_ message: String) -> some View {
        StateCard(
            icon: "exclamationmark.triangle",
            iconColor: .orange,
            title: "Couldn't load details",
            message: message,
            primaryAction: (title: "Try again", action: { Task { _ = await app.loadMetadata(for: game.id, force: true) } }),
            secondaryAction: (title: "Change match", action: { showMatch = true })
        )
    }

    private func unmatchedCard(_ metadata: GameMetadata) -> some View {
        StateCard(
            icon: "questionmark.folder",
            iconColor: Color.pwTeal,
            title: "We couldn't match this game yet",
            message: matchExplanation(metadata),
            primaryAction: (title: "Change match", action: { showMatch = true }),
            secondaryAction: (title: "Try again", action: { Task { _ = await app.loadMetadata(for: game.id, force: true) } })
        )
    }

    private func blockedCard(_ metadata: GameMetadata) -> some View {
        StateCard(
            icon: "hand.raised.fill",
            iconColor: .orange,
            title: "A forum blocked automatic lookup",
            message: blockedExplanation(metadata),
            primaryAction: (title: "Try again", action: { Task { _ = await app.loadMetadata(for: game.id, force: true) } }),
            secondaryAction: (title: "Enter link manually", action: { showMatch = true })
        )
    }

    private func blockedExplanation(_ metadata: GameMetadata) -> String {
        var lines: [String] = []
        for source in [metadata.f95, metadata.lewdcorner].compactMap({ $0 }) {
            if source.needsAuth, !source.error.isEmpty {
                lines.append(source.error)
            }
        }
        if lines.isEmpty {
            lines.append("Sign in on the PC bridge or import browser cookies for the forum, then try again.")
        }
        return lines.joined(separator: "\n\n")
    }

    private func matchExplanation(_ metadata: GameMetadata) -> String {
        let hasAlternatives = !(metadata.f95?.alternatives.isEmpty ?? true)
            || !(metadata.lewdcorner?.alternatives.isEmpty ?? true)
        let base = "Neither forum returned an exact title match. You can search again with a different title, or paste a thread link you know is correct."
        return hasAlternatives
            ? base + "\n\nClose title matches were found, so open Change match to pick the right one."
            : base
    }

    @ViewBuilder
    private func warningCard(_ warnings: [String]) -> some View {
        let shownWarnings = Array(warnings.prefix(5))
        if !shownWarnings.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                ForEach(shownWarnings.indices, id: \.self) { index in
                    HStack(alignment: .top, spacing: 8) {
                        Image(systemName: "info.circle")
                            .font(.caption)
                            .foregroundStyle(Color.pwMuted)
                            .padding(.top, 1)
                        Text(shownWarnings[index])
                            .font(.caption)
                            .foregroundStyle(Color.pwMuted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            .padding(12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .fill(Color.pwSurface.opacity(0.7))
            )
        }
    }
}

// MARK: - Supporting views

struct SectionHeader: View {
    let title: String
    var trailing: String?

    var body: some View {
        HStack {
            Text(title)
                .font(.system(.headline, design: .rounded))
                .foregroundStyle(.white)
            Spacer()
            if let trailing {
                Text(trailing)
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(Color.pwFaint)
            }
        }
    }
}

struct TagChip: View {
    let text: String

    var body: some View {
        Text(text)
            .font(.caption.weight(.medium))
            .foregroundStyle(.white.opacity(0.84))
            .padding(.horizontal, 11)
            .padding(.vertical, 6)
            .background(Capsule().fill(Color.pwSurfaceRaised))
            .overlay(Capsule().stroke(Color.pwStroke, lineWidth: 1))
    }
}

struct SourceRow: View {
    let name: String
    let info: SourceInfo?
    let emptyMessage: String

    private var statusText: String {
        guard let info else { return emptyMessage }
        if info.matched {
            return "Matched · linked thread"
        }
        if info.needsAuth {
            return info.error.isEmpty ? "Sign in on the PC to enable this source" : info.error
        }
        return info.error.isEmpty ? emptyMessage : info.error
    }

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            Image(systemName: info?.matched == true ? "checkmark.seal.fill" : "circle.dashed")
                .font(.body)
                .foregroundStyle(info?.matched == true ? Color.pwTeal : Color.pwFaint)
                .frame(width: 22)
            VStack(alignment: .leading, spacing: 2) {
                Text(name)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(.white.opacity(0.92))
                Text(statusText)
                    .font(.caption)
                    .foregroundStyle(Color.pwMuted)
                    .lineLimit(3)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 8)
            if let info, info.matched, let url = URL(string: info.url) {
                Link(destination: url) {
                    Image(systemName: "arrow.up.right.square")
                        .font(.body.weight(.medium))
                        .foregroundStyle(Color.pwTeal)
                        .frame(width: 30, height: 30)
                }
                .accessibilityLabel("Open \(name) thread in Safari")
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 12)
    }
}

struct StateCard: View {
    let icon: String
    var iconColor: Color = .white
    let title: String
    let message: String
    var showsProgress: Bool = false
    var primaryAction: (title: String, action: () -> Void)?
    var secondaryAction: (title: String, action: () -> Void)?

    var body: some View {
        VStack(spacing: 14) {
            ZStack {
                Circle().fill(iconColor.opacity(0.14)).frame(width: 56, height: 56)
                if showsProgress {
                    ProgressView().tint(iconColor)
                } else {
                    Image(systemName: icon)
                        .font(.system(size: 21, weight: .semibold))
                        .foregroundStyle(iconColor)
                }
            }
            Text(title)
                .font(.system(.headline, design: .rounded))
                .foregroundStyle(.white)
                .multilineTextAlignment(.center)
            Text(message)
                .font(.subheadline)
                .foregroundStyle(Color.pwMuted)
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
            if primaryAction != nil || secondaryAction != nil {
                HStack(spacing: 10) {
                    if let primaryAction {
                        Button(primaryAction.title, action: primaryAction.action)
                            .buttonStyle(SecondaryButtonStyle())
                    }
                    if let secondaryAction {
                        Button(secondaryAction.title, action: secondaryAction.action)
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(Color.pwTeal)
                            .padding(.horizontal, 8)
                            .padding(.vertical, 10)
                    }
                }
                .padding(.top, 2)
            }
        }
        .padding(.horizontal, 20)
        .padding(.vertical, 24)
        .frame(maxWidth: .infinity)
        .background(
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .fill(Color.pwCard)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .stroke(Color.pwStroke, lineWidth: 1)
        )
    }
}
