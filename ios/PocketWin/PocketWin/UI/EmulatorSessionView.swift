import SwiftUI
import UIKit

struct EmulatorSessionView: View {
    @EnvironmentObject private var library: GameLibraryStore
    @EnvironmentObject private var jitManager: JITManager
    @EnvironmentObject private var sharedServer: SharedFolderServer
    @Environment(\.dismiss) private var dismiss

    let game: GameEntry

    @State private var backend: VMBackend = VMBackendFactory.makeDefault()
    @State private var vmState: VMRunState = .stopped
    @State private var logs: [String] = []
    @State private var showControlsOverlay = true
    @State private var showLogDrawer = false
    @State private var directTouchMode = false

    var body: some View {
        ZStack {
            Color.black.ignoresSafeArea()

            backend.displayView
                .ignoresSafeArea()

            // Guest Status / Log Surface
            VStack(spacing: 12) {
                if vmState != .running || showLogDrawer {
                    Text(game.title)
                        .font(.headline)
                        .foregroundStyle(.white.opacity(0.9))
                    Text(statusDescription)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }

                if showLogDrawer {
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 4) {
                            ForEach(Array(logs.enumerated()), id: \.offset) { _, line in
                                Text(line)
                                    .font(.caption2.monospaced())
                                    .foregroundStyle(.green)
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(10)
                    }
                    .frame(maxHeight: 220)
                    .background(Color.white.opacity(0.08), in: RoundedRectangle(cornerRadius: 12))
                    .padding(.horizontal)
                }
            }
            .gesture(
                DragGesture(minimumDistance: 0)
                    .onChanged { value in
                        if !directTouchMode {
                            backend.sendMouseMove(dx: Int(value.translation.width), dy: Int(value.translation.height))
                        }
                    }
            )

            // Floating HUD + Virtual Gamepad
            VStack {
                topHudBar
                Spacer()
                if showControlsOverlay {
                    virtualGamepadBar
                }
            }
            .padding()
        }
        .task {
            await startSession()
        }
        .onAppear { UIApplication.shared.isIdleTimerDisabled = true }
        .onDisappear { UIApplication.shared.isIdleTimerDisabled = false }
    }

    private var topHudBar: some View {
        HStack(spacing: 10) {
            Button {
                Task {
                    await backend.stop()
                    dismiss()
                }
            } label: {
                Label("Exit", systemImage: "xmark.circle.fill")
            }
            .buttonStyle(.bordered)
            .tint(.red)

            Spacer()

            Button {
                directTouchMode.toggle()
            } label: {
                Image(systemName: directTouchMode ? "hand.tap.fill" : "computermouse.fill")
            }
            .buttonStyle(.bordered)

            Button {
                showControlsOverlay.toggle()
            } label: {
                Image(systemName: "gamecontroller.fill")
            }
            .buttonStyle(.bordered)

            Button {
                showLogDrawer.toggle()
            } label: {
                Image(systemName: "terminal.fill")
            }
            .buttonStyle(.bordered)
        }
    }

    private var virtualGamepadBar: some View {
        HStack {
            // D-Pad (WASD / Arrow scancodes)
            VStack(spacing: 6) {
                padButton("chevron.up", scancode: 0x11) // W
                HStack(spacing: 24) {
                    padButton("chevron.left", scancode: 0x1E) // A
                    padButton("chevron.right", scancode: 0x20) // D
                }
                padButton("chevron.down", scancode: 0x1F) // S
            }

            Spacer()

            // Action Buttons (Enter, Space, Esc, Left Click)
            VStack(spacing: 8) {
                HStack(spacing: 10) {
                    actionButton("ESC", scancode: 0x01)
                    actionButton("SPACE", scancode: 0x39)
                }
                HStack(spacing: 10) {
                    actionButton("ENTER", scancode: 0x1C)
                    Button("LMB") {
                        backend.sendMouseButton(button: 0, down: true)
                        backend.sendMouseButton(button: 0, down: false)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(.indigo.opacity(0.8))
                }
            }
        }
        .padding(.bottom, 8)
    }

    private func padButton(_ systemImage: String, scancode: UInt16) -> some View {
        Button {
            backend.sendKeyPress(scancode: scancode, down: true)
            backend.sendKeyPress(scancode: scancode, down: false)
        } label: {
            Image(systemName: systemImage)
                .frame(width: 40, height: 40)
                .background(Color.white.opacity(0.14), in: Circle())
        }
        .foregroundStyle(.white)
    }

    private func actionButton(_ label: String, scancode: UInt16) -> some View {
        Button(label) {
            backend.sendKeyPress(scancode: scancode, down: true)
            backend.sendKeyPress(scancode: scancode, down: false)
        }
        .buttonStyle(.bordered)
        .tint(.white)
    }

    private var statusDescription: String {
        if GPUBridgeSettings.isEnabled {
            switch vmState {
            case .stopped: return "Disconnected from Wi-Fi GPU Bridge"
            case .booting: return "Connecting to \(GPUBridgeSettings.host):\(GPUBridgeSettings.port)..."
            case .running: return "Streaming via Wi-Fi GPU Bridge (\(GPUBridgeSettings.host):\(GPUBridgeSettings.port))"
            case .error(let msg): return "Error: \(msg)"
            }
        }
        switch vmState {
        case .stopped: return "Stopped"
        case .booting: return "Booting stripped Windows image..."
        case .running: return "Running \(game.exeRelativePath) • JIT: \(jitManager.state == .active ? "ON" : "OFF")"
        case .error(let msg): return "Error: \(msg)"
        }
    }

    private func startSession() async {
        backend.onStateChange = { newState in
            vmState = newState
        }
        backend.onLogAppend = { line in
            logs.append(line)
        }

        let usingBridge = GPUBridgeSettings.isEnabled
        switch VMPreflight.evaluate(
            jitActive: jitManager.state == .active,
            hasBaseImage: library.hasBaseImage,
            remoteGPUBridge: usingBridge
        ) {
        case .blockedBaseImage:
            appendLog("[Preflight] Base image missing at \(library.baseImageURL.path)")
            vmState = .error("Base image missing. Import pocketwin-base.qcow2 in Setup or switch to Wi-Fi GPU Bridge.")
            return
        case .blockedJIT:
            appendLog("[Preflight] \(EntitlementProbe.summary())")
            vmState = .error("JIT not enabled — tap Enable JIT, then relaunch the game.")
            return
        case .ready:
            break
        }

        let config = VMConfiguration(
            baseImageURL: library.baseImageURL,
            memoryMB: MemoryBudget.clamp(
                requestedMB: game.memoryMB,
                availableBytes: pocketwin_available_memory()
            ),
            resolution: game.resolution,
            jitActive: jitManager.state == .active,
            sharedPort: sharedServer.port
        )
        let availMB = Int(pocketwin_available_memory() / (1024 * 1024))
        appendLog("[Preflight] \(EntitlementProbe.summary()) • RAM \(config.memoryMB) MB • avail \(availMB) MB")
        do {
            try await backend.start(config: config)
        } catch {
            vmState = .error(error.localizedDescription)
        }
    }

    private func appendLog(_ line: String) {
        logs.append(line)
    }
}
