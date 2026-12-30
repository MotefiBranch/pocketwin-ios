import SwiftUI

struct SetupView: View {
    @EnvironmentObject private var app: AppModel
    @SwiftUI.State private var serverAddress = ""
    @SwiftUI.State private var token = ""
    @SwiftUI.State private var connecting = false

    private var canSubmit: Bool {
        !serverAddress.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            && !token.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            && !connecting
    }

    var body: some View {
        ZStack {
            Color.pwBackground.ignoresSafeArea()
            RadialGradient(
                colors: [Color.pwAccentDeep.opacity(0.35), Color.clear],
                center: .topLeading,
                startRadius: 20,
                endRadius: 420
            )
            .ignoresSafeArea()

            ScrollView {
                VStack(alignment: .leading, spacing: 28) {
                    header
                    fields
                    connectButton
                    connectionStatus
                    footer
                }
                .padding(.horizontal, 24)
                .padding(.top, 48)
                .padding(.bottom, 40)
                .frame(maxWidth: 540, alignment: .leading)
                .frame(maxWidth: .infinity)
            }
            .scrollDismissesKeyboard(.interactively)
        }
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 16) {
            ZStack {
                RoundedRectangle(cornerRadius: 20, style: .continuous)
                    .fill(
                        LinearGradient(
                            colors: [Color.pwAccent, Color.pwAccentDeep],
                            startPoint: .topLeading,
                            endPoint: .bottomTrailing
                        )
                    )
                    .frame(width: 68, height: 68)
                Image(systemName: "play.rectangle.on.rectangle.fill")
                    .font(.system(size: 28, weight: .semibold))
                    .foregroundStyle(.white)
            }
            Text("PocketWin")
                .font(.system(size: 15, weight: .semibold, design: .rounded))
                .foregroundStyle(Color.pwTeal)
                .textCase(.uppercase)
                .kerning(1.6)
            Text("Your PC plays.\nYour iPhone shows up.")
                .font(.system(size: 34, weight: .bold, design: .rounded))
                .foregroundStyle(.white)
                .fixedSize(horizontal: false, vertical: true)
            Text("Connect to the PocketWin bridge on your Windows PC to browse your library, read game details, launch games and stream them to this screen.")
                .font(.subheadline)
                .foregroundStyle(Color.pwMuted)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private var fields: some View {
        VStack(alignment: .leading, spacing: 16) {
            VStack(alignment: .leading, spacing: 7) {
                Text("PC bridge address")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(Color.pwMuted)
                TextField("http://192.168.0.11:9780", text: $serverAddress)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .keyboardType(.URL)
                    .submitLabel(.next)
                    .padding(.horizontal, 15)
                    .padding(.vertical, 14)
                    .background(fieldBackground)
            }
            VStack(alignment: .leading, spacing: 7) {
                Text("Pairing token")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(Color.pwMuted)
                SecureField("Printed by the bridge on your PC", text: $token)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .submitLabel(.go)
                    .onSubmit { submit() }
                    .padding(.horizontal, 15)
                    .padding(.vertical, 14)
                    .background(fieldBackground)
            }
        }
    }

    private var fieldBackground: some View {
        RoundedRectangle(cornerRadius: 14, style: .continuous)
            .fill(Color.pwSurface)
            .overlay(
                RoundedRectangle(cornerRadius: 14, style: .continuous)
                    .stroke(Color.pwStroke, lineWidth: 1)
            )
    }

    private var connectButton: some View {
        Button(action: submit) {
            HStack(spacing: 8) {
                if connecting {
                    ProgressView().tint(.white)
                }
                Text(connecting ? "Finding your PC…" : "Connect to PC")
            }
        }
        .buttonStyle(PrimaryButtonStyle(enabled: canSubmit))
        .disabled(!canSubmit)
    }

    @ViewBuilder
    private var connectionStatus: some View {
        switch app.connection {
        case .offline(let message):
            HStack(alignment: .top, spacing: 10) {
                Image(systemName: "exclamationmark.triangle.fill")
                    .foregroundStyle(.orange)
                Text(message)
                    .font(.footnote)
                    .foregroundStyle(.white.opacity(0.8))
                    .fixedSize(horizontal: false, vertical: true)
            }
            .padding(14)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 14, style: .continuous)
                    .fill(Color.orange.opacity(0.10))
            )
        case .connecting:
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                Text("Looking for the PocketWin bridge on your PC…")
                    .font(.footnote)
                    .foregroundStyle(Color.pwMuted)
            }
        default:
            EmptyView()
        }
    }

    private var footer: some View {
        VStack(alignment: .leading, spacing: 10) {
            Divider().overlay(Color.pwStroke)
            Label(
                "Start the bridge on your PC with `python -m pocketwin_bridge serve`. It prints this address and the pairing token.",
                systemImage: "desktopcomputer"
            )
            .font(.footnote)
            .foregroundStyle(Color.pwMuted)
            .fixedSize(horizontal: false, vertical: true)
            Label(
                "F95 and LewdCorner accounts stay on the PC. Only the bridge token is kept in this iPhone's Keychain.",
                systemImage: "lock.shield"
            )
            .font(.footnote)
            .foregroundStyle(Color.pwMuted)
            .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func submit() {
        guard canSubmit else { return }
        connecting = true
        let address = serverAddress
        let enteredToken = token
        Task {
            _ = await app.connect(serverAddress: address, token: enteredToken)
            connecting = false
        }
    }
}

struct SettingsView: View {
    @EnvironmentObject private var app: AppModel
    @Environment(\.dismiss) private var dismiss

    @SwiftUI.State private var serverAddress = ""
    @SwiftUI.State private var token = ""
    @SwiftUI.State private var connecting = false
    @SwiftUI.State private var loaded = false
    @SwiftUI.State private var localError: String?

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("http://192.168.0.11:9780", text: $serverAddress)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .keyboardType(.URL)
                    SecureField("Pairing token", text: $token)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                } header: {
                    Text("PC Bridge")
                } footer: {
                    Text("The bridge prints its LAN address and pairing token when it starts. Enter the address, not a browser link to F95.")
                }

                Section("Connection") {
                    HStack(spacing: 10) {
                        Circle()
                            .fill(statusColor)
                            .frame(width: 8, height: 8)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(app.connection.label)
                                .font(.subheadline.weight(.semibold))
                            if !app.connection.detail.isEmpty {
                                Text(localError ?? app.connection.detail)
                                    .font(.caption)
                                    .foregroundStyle(localError == nil ? Color.secondary : Color.orange)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                        }
                    }
                    Button {
                        save()
                    } label: {
                        HStack(spacing: 8) {
                            if connecting { ProgressView().controlSize(.small) }
                            Text(connecting ? "Connecting…" : "Connect & Save")
                        }
                        .frame(maxWidth: .infinity)
                    }
                    .disabled(connecting || serverAddress.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || token.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }

                Section {
                    Text("F95 descriptions and tags are fetched by the PC bridge after you sign in there. When no F95 session is present, LewdCorner supplies the description and gallery without credentials. This iPhone never sees your F95 password or cookies.")
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                } header: {
                    Text("Metadata & privacy")
                }

                if app.hasCredentials {
                    Section {
                        Button(role: .destructive) {
                            app.disconnect()
                            dismiss()
                        } label: {
                            Text("Disconnect this iPhone")
                        }
                    } footer: {
                        Text("Removes the pairing token from the Keychain. Games and the bridge on the PC are untouched.")
                    }
                }

                Section {
                    LabeledContent("App", value: "PocketWin Next 0.1")
                    LabeledContent("Role", value: "Screen & touch for your PC")
                } header: {
                    Text("About")
                }
            }
            .navigationTitle("Settings")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Close") { dismiss() }
                }
            }
            .task {
                guard !loaded else { return }
                loaded = true
                serverAddress = app.baseURL
                token = KeychainStore.load() ?? ""
            }
        }
        .preferredColorScheme(.dark)
        .tint(.pwAccent)
    }

    private var statusColor: Color {
        switch app.connection {
        case .online: return .green
        case .connecting: return .yellow
        case .offline: return .red
        case .notConfigured: return .gray
        }
    }

    private func save() {
        localError = nil
        connecting = true
        let address = serverAddress
        let enteredToken = token
        Task {
            let success = await app.connect(serverAddress: address, token: enteredToken)
            connecting = false
            if success {
                dismiss()
            } else {
                localError = app.connection.detail
            }
        }
    }
}
