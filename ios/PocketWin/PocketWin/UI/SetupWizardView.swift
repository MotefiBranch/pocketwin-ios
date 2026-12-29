import SwiftUI
import UniformTypeIdentifiers

struct SetupWizardView: View {
    @EnvironmentObject private var library: GameLibraryStore
    @EnvironmentObject private var jitManager: JITManager
    @Environment(\.dismiss) private var dismiss

    @State private var pickingImage = false
    @State private var errorMessage: String?
    @State private var gpuBridgeEnabled = GPUBridgeSettings.isEnabled
    @State private var gpuBridgeHost = GPUBridgeSettings.host
    @State private var gpuBridgePort = String(GPUBridgeSettings.port)
    @State private var gpuBridgeAutoWake = GPUBridgeSettings.autoWakeEnabled
    @State private var gpuBridgeWakePort = String(GPUBridgeSettings.wakePort)
    @State private var gpuBridgeWakeToken = GPUBridgeSettings.wakeToken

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

                Section("3. Wi-Fi GPU Bridge (PC Offload)") {
                    Toggle("Use PC GPU over Wi-Fi (PWG1)", isOn: $gpuBridgeEnabled)
                        .onChange(of: gpuBridgeEnabled) { val in
                            GPUBridgeSettings.isEnabled = val
                        }
                    TextField("PC LAN / Tailscale IP", text: $gpuBridgeHost)
                        .keyboardType(.decimalPad)
                        .autocorrectionDisabled()
                        .onChange(of: gpuBridgeHost) { val in
                            GPUBridgeSettings.host = val.trimmingCharacters(in: .whitespacesAndNewlines)
                        }
                    TextField("Port (default 9777)", text: $gpuBridgePort)
                        .keyboardType(.numberPad)
                        .onChange(of: gpuBridgePort) { val in
                            if let p = UInt16(val.trimmingCharacters(in: .whitespacesAndNewlines)), p > 0 {
                                GPUBridgeSettings.port = p
                            }
                        }
                    Toggle("Auto-start PC bridge when offline", isOn: $gpuBridgeAutoWake)
                        .onChange(of: gpuBridgeAutoWake) { val in
                            GPUBridgeSettings.autoWakeEnabled = val
                        }
                    TextField("Wake Port (default 9778)", text: $gpuBridgeWakePort)
                        .keyboardType(.numberPad)
                        .onChange(of: gpuBridgeWakePort) { val in
                            if let p = UInt16(val.trimmingCharacters(in: .whitespacesAndNewlines)), p > 0 {
                                GPUBridgeSettings.wakePort = p
                            }
                        }
                    SecureField("Wake Token (from install_wake_service.ps1)", text: $gpuBridgeWakeToken)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                        .onChange(of: gpuBridgeWakeToken) { val in
                            GPUBridgeSettings.wakeToken = val
                        }
                    Text("Run wifi-gpu-bridge\\install_wake_service.ps1 once on Windows to register the on-demand bridge task and get your Wake Token.")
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
