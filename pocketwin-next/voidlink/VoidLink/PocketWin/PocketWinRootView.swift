import SwiftUI

/// PocketWin's full-screen library root. Replaces VoidLink's host/app home
/// while keeping VoidLink's stream view and in-game UI untouched.
struct PocketWinRootView: View {
    @ObservedObject var app: AppModel

    var body: some View {
        Group {
            if app.hasCredentials {
                LibraryView()
            } else {
                SetupView()
            }
        }
        .environmentObject(app)
        .preferredColorScheme(.dark)
        .tint(.pwAccent)
        .task {
            await app.bootstrap()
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
