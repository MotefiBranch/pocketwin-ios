import SwiftUI
import UniformTypeIdentifiers

struct SetupWizardView: View {
    @EnvironmentObject private var library: GameLibraryStore
    @EnvironmentObject private var jitManager: JITManager
    @Environment(\.dismiss) private var dismiss

    @State private var pickingImage = false
    @State private var errorMessage: String?

    var body: some View {
        NavigationStack {
            List {
                Section("1. JIT via StikDebug") {
                    HStack {
                        Label(
                            jitManager.state == .active ? "JIT Enabled" : "JIT Required for Full Speed",
                            systemImage: jitManager.state == .active ? "checkmark.seal.fill" : "bolt.trianglebadge.exclamationmark"
                        )
                        .foregroundStyle(jitManager.state == .active ? .green : .orange)
                        Spacer()
                        if jitManager.state != .active {
                            Button("Enable") {
                                jitManager.requestStikDebugJIT()
                            }
                            .buttonStyle(.borderedProminent)
                        }
                    }
                    Text("Make sure PocketWin is signed via SideStore/AltStore (keeps get-task-allow), LocalDevVPN is active, and StikDebug has your pairing file.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }

                Section("2. Stripped Windows Base Image") {
                    HStack {
                        Label(
                            library.hasBaseImage ? "pocketwin-base.qcow2 Installed" : "Base Image Not Found",
                            systemImage: library.hasBaseImage ? "checkmark.circle.fill" : "externaldrive.badge.plus"
                        )
                        .foregroundStyle(library.hasBaseImage ? .green : .orange)
                        Spacer()
                        Button("Import QCOW2") {
                            pickingImage = true
                        }
                        .buttonStyle(.bordered)
                    }
                    Text("Build pocketwin-base.qcow2 using windows-os-builder on PC, then import it here or place it in Files > On My iPhone > PocketWin > System.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            .navigationTitle("System & JIT Setup")
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                }
            }
            .fileImporter(
                isPresented: $pickingImage,
                allowedContentTypes: [.data, .item],
                allowsMultipleSelection: false
            ) { result in
                if case .success(let urls) = result, let url = urls.first {
                    do {
                        try library.importBaseImage(from: url)
                    } catch {
                        errorMessage = error.localizedDescription
                    }
                }
            }
            .alert("Error", isPresented: Binding(
                get: { errorMessage != nil },
                set: { if !$0 { errorMessage = nil } }
            )) {
                Button("OK", role: .cancel) {}
            } message: {
                Text(errorMessage ?? "")
            }
        }
    }
}
