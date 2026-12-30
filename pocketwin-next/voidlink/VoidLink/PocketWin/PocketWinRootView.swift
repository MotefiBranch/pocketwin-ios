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
