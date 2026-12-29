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
    @State private var directTouchMode = GPUBridgeSettings.isEnabled
    @State private var lastDragLocation: CGPoint?
    @State private var tapFlashPoint: CGPoint?

    var body: some View {
        ZStack {
            Color.black.ignoresSafeArea()

            GeometryReader { geo in
                ZStack {
                    backend.displayView
                        .frame(width: geo.size.width, height: geo.size.height)

                    // Transparent touch surface covering the whole video frame (behind HUD buttons).
                    Color.clear
                        .contentShape(Rectangle())
                        .gesture(
                            DragGesture(minimumDistance: 0)
                                .onChanged { value in
                                    if directTouchMode {
                                        let pt = normalizedPoint(for: value.location, in: geo.size)
                                        backend.sendMouseAbsolute(normX: pt.x, normY: pt.y)
                                    } else {
                                        let prev = lastDragLocation ?? value.startLocation
                                        let dx = Int((value.location.x - prev.x) * 2.0)
                                        let dy = Int((value.location.y - prev.y) * 2.0)
                                        lastDragLocation = value.location
                                        if dx != 0 || dy != 0 {
                                            backend.sendMouseMove(dx: dx, dy: dy)
                                        }
                                    }
                                }
                                .onEnded { value in
                                    let dist = hypot(
                                        value.location.x - value.startLocation.x,
                                        value.location.y - value.startLocation.y
                                    )
                                    lastDragLocation = nil
                                    if directTouchMode && dist < 24 {
                                        let pt = normalizedPoint(for: value.location, in: geo.size)
                                        backend.sendMouseAbsolute(normX: pt.x, normY: pt.y)
                                        tapFlashPoint = value.location
                                        Task { @MainActor in
                                            backend.sendMouseButton(button: 0, down: true)
                                            try? await Task.sleep(nanoseconds: 65_000_000)
                                            backend.sendMouseButton(button: 0, down: false)
                                            try? await Task.sleep(nanoseconds: 160_000_000)
                                            tapFlashPoint = nil
                                        }
                                    }
                                }
                        )

                    if let flash = tapFlashPoint {
                        Circle()
                            .stroke(Color.cyan.opacity(0.9), lineWidth: 2)
                            .frame(width: 28, height: 28)
                            .position(flash)
                            .allowsHitTesting(false)
                    }
                }
            }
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
            .allowsHitTesting(showLogDrawer)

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
                Label(
                    directTouchMode ? "TAP" : "LOOK",
                    systemImage: directTouchMode ? "hand.tap.fill" : "computermouse.fill"
                )
                .font(.caption.bold())
            }
            .buttonStyle(.bordered)
            .tint(directTouchMode ? .cyan : .indigo)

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
                        tapMouseButton(0)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(.indigo.opacity(0.8))
                }
            }
        }
        .padding(.bottom, 8)
    }

    private func normalizedPoint(for location: CGPoint, in container: CGSize) -> CGPoint {
        let aspect = CGFloat(game.resolution.width) / max(1.0, CGFloat(game.resolution.height))
        let containerAspect = container.width / max(1.0, container.height)
        let fitted: CGRect
        if containerAspect > aspect {
            let h = container.height
            let w = h * aspect
            fitted = CGRect(x: (container.width - w) * 0.5, y: 0, width: w, height: h)
        } else {
            let w = container.width
            let h = w / aspect
            fitted = CGRect(x: 0, y: (container.height - h) * 0.5, width: w, height: h)
        }
        let nx = max(0.0, min(1.0, (location.x - fitted.minX) / max(1.0, fitted.width)))
        let ny = max(0.0, min(1.0, (location.y - fitted.minY) / max(1.0, fitted.height)))
        return CGPoint(x: nx, y: ny)
    }

    private func tapKey(_ scancode: UInt16) {
        Task { @MainActor in
            backend.sendKeyPress(scancode: scancode, down: true)
            try? await Task.sleep(nanoseconds: 65_000_000)
            backend.sendKeyPress(scancode: scancode, down: false)
        }
    }

    private func tapMouseButton(_ button: Int) {
        Task { @MainActor in
            backend.sendMouseButton(button: button, down: true)
            try? await Task.sleep(nanoseconds: 65_000_000)
            backend.sendMouseButton(button: button, down: false)
        }
    }

    private func padButton(_ systemImage: String, scancode: UInt16) -> some View {
        Button {
            tapKey(scancode)
        } label: {
            Image(systemName: systemImage)
                .frame(width: 40, height: 40)
                .background(Color.white.opacity(0.14), in: Circle())
        }
        .foregroundStyle(.white)
    }

    private func actionButton(_ label: String, scancode: UInt16) -> some View {
        Button(label) {
            tapKey(scancode)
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
