import SwiftUI

@main
struct PocketWinNextApp: App {
    @StateObject private var app = AppModel()

    var body: some Scene {
        WindowGroup {
            RootView()
                .environmentObject(app)
                .preferredColorScheme(.dark)
                .tint(.pwAccent)
        }
    }
}

struct RootView: View {
    @EnvironmentObject private var app: AppModel

    var body: some View {
        Group {
            if app.hasCredentials {
                LibraryView()
            } else {
                SetupView()
            }
        }
        .task {
            await app.bootstrap()
        }
    }
}

struct ConnectionPill: View {
    @EnvironmentObject private var app: AppModel
    let connection: AppModel.Connection

    var body: some View {
        Button {
            if !connection.isBusy && app.hasCredentials {
                Task { await app.refreshCatalog() }
            }
        } label: {
            HStack(spacing: 6) {
                Circle()
                    .fill(dotColor)
                    .frame(width: 7, height: 7)
                Text(connection.label)
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.white.opacity(0.82))
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
            .background(Capsule().fill(Color.pwSurface))
            .overlay(Capsule().stroke(Color.pwStroke, lineWidth: 1))
        }
        .buttonStyle(.plain)
        .accessibilityLabel("PC bridge status: \(connection.label). Tap to retry.")
    }

    private var dotColor: Color {
        switch connection {
        case .online: return .green
        case .connecting: return .yellow
        case .offline: return .red
        case .notConfigured: return .gray
        }
    }
}
